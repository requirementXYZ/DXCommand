"""DX Command server: wires rig, spots, DXCC, propagation, WSJT-X and the web UI.

All sources (rig / spot feeds / FT8 decodes / solar) are hot-swappable at runtime
via POST /api/config, so the browser Setup panel can switch between demo
simulators and the real OmniRig / cluster / RBN / WSJT-X without a restart.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import re
import time

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from . import __version__
from .alerts import AlertEngine
from .bus import EventBus
from .config import (BUNDLED_DIR, DATA_DIR, STATIC_DIR, _merge, grid_to_latlon,
                     load_config, save_config, update_config_file)
from .dxcc.cty import bearing_distance, load_database
from .dxcc.logsync import LogSync
from .dxcc.lotw import LotwError, LotwSync
from .secure import SecretError, is_protected, merge_secret, protect, reveal
from .dxcc.tracker import NeededTracker
from .dxped.calendar import load_dxpeditions
from .propagation.beacons import transmitting_now
from .propagation.solar import SolarService
from .models import (ConfigPatch, FreqRequest, ModeRequest, ReplyRequest,
                     TuneRequest, WatchRequest)
from .rig.base import mode_for_spot
from .security import (TOKEN_HEADER, host_allowed, new_token, origin_allowed,
                       requires_token, token_valid, write_token_file)
from .watchdog import Watchdog, watchdog_enabled
from .rig.simulator import SimulatedRig
from .spots.cluster_client import ClusterClient
from .spots.parser import BANDS, Spot, band_for
from .spots.persist import SpotDB
from .spots.simulator import SpotSimulator
from .spots.store import SpotStore
from .wsjtx.listener import WsjtxService
from .wsjtx.protocol import Decode, QsoLogged, Status
from .wsjtx.simulator import WsjtxSimulator

WORLDMAP_URL = ("https://raw.githubusercontent.com/johan/world.geo.json/"
                "master/countries.geo.json")
MATRIX_BANDS = [name for name, _, _ in BANDS if name != "60m"]
MATRIX_MODES = ["CW", "FT8", "FT4", "SSB"]

cfg = load_config()
bus = EventBus()
app = FastAPI(title="DX Command", version=__version__)

HOME_LAT, HOME_LON = grid_to_latlon(cfg.grid)
cty = load_database(DATA_DIR, BUNDLED_DIR, cfg.offline)
tracker = NeededTracker(cty, DATA_DIR / "worked.json")
store = SpotStore(max_age_s=cfg["spots"]["max_age_min"] * 60,
                  max_count=cfg["spots"]["max_count"])
spotdb = SpotDB(DATA_DIR / "spots.db")
watch_list: set[str] = {c.upper() for c in cfg["watch_list"]}

# Fresh secret every launch; embedded in the page we serve and published to
# local helpers (the tray) through a user-readable file.
APP_TOKEN = new_token()

_loop: asyncio.AbstractEventLoop | None = None

# Active services (hot-swappable)
rig = None
spot_source = None            # ClusterClient | SpotSimulator
rbn_client: ClusterClient | None = None
solar_svc: SolarService | None = None
wsjtx_svc = None              # WsjtxService | WsjtxSimulator | None
logsync_svc: LogSync | None = None
lotw_sync = LotwSync(DATA_DIR / "lotw_state.json")
_lotw_lock = asyncio.Lock()
_config_lock = asyncio.Lock()

# Migrate any plaintext LoTW password to a DPAPI-protected blob at startup.
if cfg["lotw"].get("password") and not is_protected(cfg["lotw"]["password"]):
    cfg.raw["lotw"]["password"] = protect(cfg["lotw"]["password"])
    save_config(cfg.raw)
    print("[secure] LoTW password encrypted at rest (DPAPI)")


def public_config() -> dict:
    """cfg.raw safe for the browser: never echo stored secrets."""
    import copy as _copy
    out = _copy.deepcopy(cfg.raw)
    lotw = out.get("lotw", {})
    lotw["password_set"] = bool(lotw.get("password"))
    lotw["password"] = ""
    return out


def my_continent() -> str:
    ent = cty.lookup(cfg.callsign)
    return ent.cont if ent else "NA"


alert_engine = AlertEngine(lambda: cfg["alerts"], my_continent(),
                           lambda frame: bus.publish("alert", frame, sticky=False),
                           has_log=lambda: bool(tracker.worked))


# ---------------------------------------------------------------- enrichment
def enrich(spot: Spot) -> Spot:
    ent = cty.lookup(spot.dx_call)
    if ent:
        az, dist = bearing_distance(HOME_LAT, HOME_LON, ent.lat, ent.lon)
        spot.dxcc = {**ent.to_dict(), "azimuth": az, "distance_km": dist}
    spot.needed = tracker.needed(spot.dx_call, spot.band, spot.mode)
    spot.watched = spot.dx_call in watch_list
    for sp in spot.spotters:
        if not sp.get("cont"):
            s_ent = cty.lookup(sp["call"])
            sp["cont"] = s_ent.cont if s_ent else None
    return spot


def on_spot(spot: Spot) -> None:
    spot.watched = spot.dx_call in watch_list
    keep = cfg["cluster"].get("keep_modes")
    if keep and spot.mode not in keep and not spot.watched:
        return
    enrich(spot)
    spotdb.record(spot)
    stored, _is_new = store.add(spot)
    alert_engine.check_spot(stored)
    bus.publish("spot", stored.to_dict(), sticky=False)


def on_cluster_status(msg: str) -> None:
    bus.publish("cluster_status", {"text": msg, "ts": int(time.time())})


def on_rbn_status(msg: str) -> None:
    bus.publish("rbn_status", {"text": msg, "ts": int(time.time())})


def on_rig_change(state) -> None:
    # May be called from the OmniRig COM thread.
    if _loop and _loop.is_running():
        _loop.call_soon_threadsafe(bus.publish, "rig", state.to_dict())


CALL_RE = re.compile(r"^[A-Z0-9/]{3,}$")


def sender_of(message: str) -> str | None:
    """Extract the transmitting callsign from an FT8 message."""
    toks = message.replace("<", "").replace(">", "").split()
    if not toks:
        return None
    if toks[0] == "CQ":
        for t in toks[1:]:
            if len(t) >= 3 and any(c.isdigit() for c in t) and CALL_RE.match(t):
                return t
        return None
    if len(toks) >= 2 and CALL_RE.match(toks[1]) and any(c.isdigit() for c in toks[1]):
        return toks[1]
    return None


def on_wsjtx_decode(d: Decode) -> None:
    call = sender_of(d.message)
    ent = cty.lookup(call) if call else None
    frame = {
        "key": f"{d.time_ms}|{d.delta_f}|{d.message}",
        "time_ms": d.time_ms, "snr": d.snr, "dt": d.delta_t, "df": d.delta_f,
        "message": d.message, "call": call,
        "cq": d.message.startswith("CQ "),
        "entity": ent.name if ent else None,
        "cont": ent.cont if ent else None,
        "needed": tracker.needed(call, "", "FT8") if call else "",
        "watched": bool(call and call in watch_list),
    }
    alert_engine.check_decode(frame)
    bus.publish("wsjtx_decode", frame, sticky=False)


def on_wsjtx_status(s: Status) -> None:
    bus.publish("wsjtx_status", {
        "dial_mhz": s.dial_freq / 1e6, "mode": s.mode, "dx_call": s.dx_call,
        "transmitting": s.transmitting, "de_call": s.de_call, "ts": int(time.time()),
    })


def on_wsjtx_qso(q: QsoLogged) -> None:
    band = band_for(q.tx_freq / 1000)
    mode = "FT8" if q.mode.upper() in ("FT8", "MFSK") else q.mode.upper()
    tracker.record_qso(q.dx_call, band, mode)
    bus.publish("qso_logged", {"call": q.dx_call, "band": band, "mode": mode},
                sticky=False)
    bus.publish("tracker_stats", tracker.stats())


def on_log_imported(name: str, result: dict) -> None:
    for s in store.all():
        s.needed = tracker.needed(s.dx_call, s.band, s.mode)
    bus.publish("tracker_stats", tracker.stats())
    bus.publish("log_sync", {"file": name, **result, "ts": int(time.time())},
                sticky=False)


# ------------------------------------------------------- service management
async def refresh_cty() -> None:
    """If we're online but still running on the bundled prefix subset,
    download the full cty.dat now and swap it in — no restart needed."""
    global cty
    if cfg.offline or cty.source == "cty.dat":
        return
    new_db = await asyncio.to_thread(load_database, DATA_DIR, BUNDLED_DIR, False)
    if new_db.source == "cty.dat":
        cty = new_db
        tracker.cty = new_db


async def start_rig() -> None:
    global rig
    if rig:
        with contextlib.suppress(Exception):
            await rig.stop()
    if cfg["rig"]["backend"] == "omnirig":
        from .rig.omnirig_backend import OmniRigBackend
        rig = OmniRigBackend(cfg["rig"]["rig_number"], cfg["rig"]["poll_ms"],
                             on_change=on_rig_change)
    else:
        rig = SimulatedRig(on_change=lambda st: bus.publish("rig", st.to_dict()))
    await rig.start()
    bus.publish("rig", rig.get_state().to_dict())


async def start_spot_source() -> None:
    global spot_source, rbn_client
    for svc in (spot_source, rbn_client):
        if svc:
            with contextlib.suppress(Exception):
                await svc.stop()
    rbn_client = None
    if cfg["cluster"].get("simulate"):
        spot_source = SpotSimulator(on_spot, on_cluster_status)
        bus.publish("rbn_status", {"text": "simulated (RBN spots mixed in)",
                                   "ts": int(time.time())})
    else:
        spot_source = ClusterClient(cfg["cluster"]["host"], cfg["cluster"]["port"],
                                    cfg.callsign, on_spot, on_cluster_status,
                                    cfg["cluster"].get("init_commands"))
        if cfg["rbn"].get("enabled", True):
            rbn_client = ClusterClient(cfg["rbn"]["host"], cfg["rbn"]["port"],
                                       cfg.callsign, on_spot, on_rbn_status,
                                       init_commands=[])
            rbn_client.start()
        else:
            bus.publish("rbn_status", {"text": "disabled", "ts": int(time.time())})
    spot_source.start()


async def start_wsjtx() -> None:
    global wsjtx_svc
    if wsjtx_svc:
        with contextlib.suppress(Exception):
            await wsjtx_svc.stop()
        wsjtx_svc = None
    if cfg["wsjtx"].get("simulate"):
        wsjtx_svc = WsjtxSimulator(on_wsjtx_decode, on_wsjtx_status, cfg.callsign)
        wsjtx_svc.start()
    elif cfg["wsjtx"]["enabled"]:
        wsjtx_svc = WsjtxService(cfg["wsjtx"]["udp_port"], on_wsjtx_decode,
                                 on_wsjtx_status, on_wsjtx_qso,
                                 lambda cid: bus.publish(
                                     "wsjtx_status",
                                     {"heartbeat": cid, "ts": int(time.time())}))
        await wsjtx_svc.start()
        bus.publish("wsjtx_status", {"listening": cfg["wsjtx"]["udp_port"],
                                     "ts": int(time.time())})
    else:
        bus.publish("wsjtx_status", {"disabled": True, "ts": int(time.time())})


async def start_solar() -> None:
    global solar_svc
    if solar_svc:
        with contextlib.suppress(Exception):
            await solar_svc.stop()
    solar_svc = SolarService(cfg.offline, lambda d: bus.publish("solar", d))
    solar_svc.start()


def publish_app_info() -> None:
    bus.publish("app_info", {
        "version": __version__, "callsign": cfg.callsign, "grid": cfg.grid,
        "demo": cfg["rig"]["backend"] == "simulator",
        "home": {"lat": HOME_LAT, "lon": HOME_LON},
        "my_continent": my_continent(),
        "watch_list": sorted(watch_list),
        "alerts": cfg["alerts"],
    })


def seed_store_from_history() -> None:
    """Rebuild the in-memory spot list from persisted events after a restart."""
    events = spotdb.recent(cfg["spots"]["max_age_min"] * 60)
    for ev in events:
        spot = Spot(dx_call=ev["dx_call"], freq=ev["freq"], band=ev["band"],
                    mode=ev["mode"], ts=ev["ts"], spotter=ev["spotter"] or "",
                    comment=ev["comment"] or "", source=ev["source"] or "history",
                    snr=ev["snr"], split_tx_khz=ev["split_tx"])
        spot.spotters = [{"call": spot.spotter, "cont": None, "snr": spot.snr,
                          "ts": spot.ts}]
        enrich(spot)
        store.add(spot)
    if events:
        print(f"[persist] restored {len(store.all())} spots from history")


# ---------------------------------------------------------------- lifecycle
watchdog = Watchdog()

# Long-lived tasks we own, so shutdown can cancel and await them rather than
# letting the loop tear them down mid-await.
_background: list[asyncio.Task] = []


def _spawn(coro, name: str) -> None:
    _background.append(asyncio.create_task(coro, name=name))


async def startup() -> None:
    global _loop, logsync_svc
    _loop = asyncio.get_running_loop()
    write_token_file(DATA_DIR, APP_TOKEN)
    if watchdog_enabled():
        watchdog.start_thread()
        print("[watchdog] armed - server exits when the dashboard window closes")
    seed_store_from_history()
    await start_rig()
    await start_spot_source()
    await start_solar()
    await start_wsjtx()
    logsync_svc = LogSync(lambda: cfg["logsync"], tracker, on_log_imported)
    logsync_svc.start()
    _spawn(beacon_ticker(), "beacons")
    _spawn(publish_dxped(), "dxped")
    _spawn(lotw_auto_task(), "lotw")
    bus.publish("tracker_stats", tracker.stats())
    publish_app_info()


async def shutdown() -> None:
    for task in _background:
        task.cancel()
    if _background:
        await asyncio.gather(*_background, return_exceptions=True)
    _background.clear()
    for s in (spot_source, rbn_client, solar_svc, wsjtx_svc, logsync_svc, rig):
        if s:
            with contextlib.suppress(Exception):
                await s.stop()
    spotdb.close()


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    await startup()
    try:
        yield
    finally:
        await shutdown()


app.router.lifespan_context = lifespan


async def run_lotw_sync() -> dict:
    """Run a LoTW pull in a worker thread; refresh needed-flags on success."""
    async with _lotw_lock:
        lotw = cfg["lotw"]
        try:
            password = reveal(lotw.get("password", ""))
        except SecretError as exc:
            raise LotwError(str(exc)) from None
        result = await asyncio.to_thread(
            lotw_sync.sync, lotw.get("username", ""), password, tracker)
    on_log_imported("LoTW", {"qsos": result["worked_qsos"] + result["confirmed_qsls"],
                             "slots_added": result["slots_added"]})
    return result


async def lotw_auto_task() -> None:
    while True:
        try:
            hours = max(float(cfg["lotw"].get("auto_hours", 24)), 1)
            if cfg["lotw"].get("enabled") and not cfg.offline:
                try:
                    r = await run_lotw_sync()
                    print(f"[lotw] auto-sync: +{r['slots_added']} slots")
                except LotwError as exc:
                    print(f"[lotw] auto-sync failed: {exc}")
            await asyncio.sleep(hours * 3600)
        except asyncio.CancelledError:
            return


async def beacon_ticker() -> None:
    while True:
        bus.publish("beacons", transmitting_now(time.time()))
        await asyncio.sleep(2)


async def publish_dxped() -> None:
    data = await load_dxpeditions(DATA_DIR, BUNDLED_DIR, cfg.offline)
    bus.publish("dxped", data)


# ---------------------------------------------------------------- websocket
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    # HTTP middleware does not run for websockets, so repeat the checks here.
    # Browsers always send Origin on a websocket handshake and script cannot
    # forge it, so this is what stops a hostile page subscribing to the feed.
    if not host_allowed(ws.headers.get("host"), cfg.port) or \
            not origin_allowed(ws.headers.get("origin"), cfg.port):
        await ws.close(code=1008)
        return
    await ws.accept()
    q = bus.subscribe()
    try:
        for frame in bus.snapshot():
            await ws.send_text(frame)
        while True:
            await ws.send_text(await q.get())
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        bus.unsubscribe(q)


# ---------------------------------------------------------------- REST API
@app.get("/heartbeat")
@app.post("/heartbeat")
async def api_heartbeat():
    """Page keep-alive (also used by the tray to probe whether we're up)."""
    watchdog.beat()
    return {"ok": True}


@app.post("/shutdown")
async def api_shutdown():
    """Localhost-only server; used by the tray launcher's Stop/Exit items."""
    import threading as _threading
    _threading.Timer(0.3, lambda: os._exit(0)).start()
    return {"ok": True}


@app.get("/api/spots")
async def api_spots():
    return [s.to_dict() for s in store.all()]


@app.get("/api/alerts")
async def api_alerts():
    return list(alert_engine.log)


@app.post("/api/lotw/sync")
async def api_lotw_sync():
    try:
        result = await run_lotw_sync()
        return {"ok": True, **result}
    except LotwError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)


@app.get("/api/worked")
async def api_worked():
    """Full worked/confirmed state for the DXCC table view."""
    return {"bands": MATRIX_BANDS, "modes": MATRIX_MODES,
            "entities": tracker.worked, "stats": tracker.stats()}


@app.get("/api/matrix")
async def api_matrix(call: str):
    call = call.upper().strip()
    ent = cty.lookup(call)
    if not ent:
        return JSONResponse({"error": f"cannot resolve {call} to a DXCC entity"},
                            status_code=404)
    return {
        "call": call,
        "entity": ent.to_dict(),
        "bands": MATRIX_BANDS,
        "modes": MATRIX_MODES,
        "status": tracker.entity_matrix(ent.name, MATRIX_BANDS, MATRIX_MODES),
        "activity": spotdb.activity_summary(call),
        "timeline": spotdb.timeline(call, 24),
        "watched": call in watch_list,
    }


@app.post("/api/rig/tune")
async def api_tune(body: TuneRequest):
    freq_hz = int(body.freq_khz * 1000)
    mode = mode_for_spot(body.mode) if body.mode else None
    split_tx = int(body.split_tx_khz * 1000) if body.split_tx_khz else None
    await rig.tune(freq_hz, mode, split_tx)
    return {"ok": True, "freq_hz": freq_hz, "mode": mode, "split_tx_hz": split_tx}


@app.post("/api/rig/freq")
async def api_freq(body: FreqRequest):
    await rig.set_simplex(body.freq_hz)
    return {"ok": True}


@app.post("/api/rig/mode")
async def api_mode(body: ModeRequest):
    await rig.set_mode(body.mode)
    return {"ok": True}


@app.get("/api/rig")
async def api_rig():
    return rig.get_state().to_dict()


@app.get("/api/config")
async def api_config_get():
    return public_config()


@app.post("/api/config")
async def api_config_set(req: Request):
    """Apply settings from the Setup panel: persist and hot-swap services."""
    global HOME_LAT, HOME_LON
    try:
        raw = await req.json()
    except Exception:  # noqa: BLE001 - malformed JSON
        return JSONResponse({"ok": False, "error": "invalid JSON"}, status_code=400)
    try:
        # exclude_unset keeps "only patch what was sent" semantics, which the
        # keep-stored-password rule below depends on.
        patch = ConfigPatch.model_validate(raw).model_dump(exclude_unset=True,
                                                           exclude_none=True)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"]) or "request"
        return JSONResponse({"ok": False, "error": f"{where}: {first['msg']}"},
                            status_code=400)
    if "callsign" in patch:
        patch["callsign"] = patch["callsign"] or "N0CALL"
    if "lotw" in patch and isinstance(patch["lotw"], dict):
        # Blank/absent password keeps the stored one; new values are encrypted.
        # Clearing the username clears the stored credential with it.
        if patch["lotw"].get("username", "not-present") == "":
            patch["lotw"]["password"] = ""
        else:
            patch["lotw"]["password"] = merge_secret(
                cfg["lotw"].get("password", ""),
                (patch["lotw"].get("password") or "").strip() or None)
        patch["lotw"].pop("password_set", None)
    # Only service-affecting keys warrant restarting connections; alert or
    # log-sync tweaks must not drop the cluster/rig/WSJT-X links.
    service_keys = {"callsign", "grid", "rig", "cluster", "wsjtx", "rbn", "offline"}
    services_touched = bool(service_keys & patch.keys())
    async with _config_lock:
        cfg.raw = _merge(cfg.raw, patch)
        save_config(cfg.raw)
        if services_touched:
            # Explicit UI choices override any launch-time demo forcing.
            cfg.raw["demo_mode"] = False
            save_config(cfg.raw)
            HOME_LAT, HOME_LON = grid_to_latlon(cfg.grid)
            await refresh_cty()      # pull the full country list if now online
            alert_engine.my_continent = my_continent()
            await start_rig()
            await start_spot_source()
            await start_solar()
            await start_wsjtx()
            asyncio.create_task(publish_dxped(), name="dxped-refresh")
            for s in store.all():
                enrich(s)
        publish_app_info()
    return {"ok": True, "config": public_config(),
            "cty": {"entities": len(cty.entities), "source": cty.source}}


@app.post("/api/adif")
async def api_adif(req: Request):
    text = (await req.body()).decode("utf-8", "replace")
    result = tracker.import_adif(text)
    on_log_imported("manual import", result)
    return result


@app.post("/api/watch")
async def api_watch(body: WatchRequest):
    call = body.call
    if body.remove:
        watch_list.discard(call)
    else:
        watch_list.add(call)
    for s in store.all():
        s.watched = s.dx_call in watch_list
    cfg.raw["watch_list"] = sorted(watch_list)
    update_config_file(watch_list=sorted(watch_list))
    bus.publish("watch_list", sorted(watch_list))
    return {"watch_list": sorted(watch_list)}


@app.post("/api/wsjtx/reply")
async def api_wsjtx_reply(body: ReplyRequest):
    ok = (isinstance(wsjtx_svc, WsjtxService) and wsjtx_svc.reply_to(body.key))
    return {"ok": ok, "reason": None if ok else "WSJT-X not connected (or demo mode)"}


@app.get("/api/worldmap")
async def api_worldmap():
    cache = DATA_DIR / "worldmap.geo.json"
    if not cache.exists() and not cfg.offline:
        try:
            import httpx
            async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
                r = await client.get(WORLDMAP_URL)
                r.raise_for_status()
            cache.write_bytes(r.content)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=404)
    if cache.exists():
        return FileResponse(cache, media_type="application/geo+json")
    return JSONResponse({"error": "offline"}, status_code=404)


# Generous enough for a large ADIF log upload, small everywhere else.
MAX_BODY_BYTES = 1_000_000
MAX_ADIF_BYTES = 256_000_000

# Only our own assets, no remote anything, no inline event handlers. The
# dashboard already loads every script and style from local files.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; "
       "img-src 'self' data:; connect-src 'self'; font-src 'self'; "
       "object-src 'none'; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'none'")


def _deny(reason: str, status: int = 403) -> JSONResponse:
    return JSONResponse({"ok": False, "error": reason}, status_code=status)


@app.middleware("http")
async def guard(request: Request, call_next):
    """Host/Origin/token checks, body limits, and security headers.

    See app/security.py for why localhost alone is not enough.
    """
    port = cfg.port
    if not host_allowed(request.headers.get("host"), port):
        return _deny("unexpected Host header (possible DNS rebinding)", 400)
    if not origin_allowed(request.headers.get("origin"), port):
        return _deny("cross-origin requests are not accepted", 403)

    limit = (MAX_ADIF_BYTES if request.url.path.startswith("/api/adif")
             else MAX_BODY_BYTES)
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        return _deny("invalid Content-Length", 400)
    if declared > limit:
        return _deny(f"request body too large (limit {limit} bytes)", 413)

    if requires_token(request.method, request.url.path):
        if not token_valid(request.headers.get(TOKEN_HEADER), APP_TOKEN):
            return _deny(
                "missing or invalid app token - open the dashboard from the "
                "DX Command window rather than posting to it directly", 403)

    response = await call_next(request)
    if not request.url.path.startswith("/api"):
        # Upgrades must never run mixed cached frontend against a new backend.
        response.headers["Cache-Control"] = "no-cache"
    response.headers["Content-Security-Policy"] = CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/", response_class=HTMLResponse)
@app.get("/index.html", response_class=HTMLResponse)
async def index():
    """Serve the dashboard with this launch's token embedded.

    Same-origin script can read it; a hostile page cannot read our HTML
    cross-origin, so it can never present the header on a mutating request.
    """
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    html = html.replace("<head>", f'<head>\n<meta name="dx-token" '
                                  f'content="{APP_TOKEN}">', 1)
    if "dx-token" not in html:      # no <head> (shouldn't happen) - prepend
        html = f'<meta name="dx-token" content="{APP_TOKEN}">' + html
    return HTMLResponse(html)


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
