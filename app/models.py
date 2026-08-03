"""Typed, bounded request models.

Every endpoint that changes something validates its input here rather than
indexing into raw JSON. Bounds are deliberately generous enough for real
stations (OmniRig drives VHF/UHF rigs too) but tight enough that malformed or
hostile input is rejected before it reaches the radio, the config file or the
filesystem.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# 1 kHz .. 3 GHz - covers every rig OmniRig supports without allowing nonsense.
MIN_KHZ, MAX_KHZ = 1.0, 3_000_000.0
MIN_HZ, MAX_HZ = 1_000, 3_000_000_000

RigMode = Literal["CW", "CW-R", "USB", "LSB", "DATA-U", "DATA-L", "AM", "FM"]
# Modes as they arrive from spots/decodes; mapped to a rig mode server-side.
SpotMode = Literal["CW", "CW-R", "USB", "LSB", "DATA-U", "DATA-L", "AM", "FM",
                   "FT8", "FT4", "SSB", "RTTY", "DIGI", "OTHER"]


class Strict(BaseModel):
    """Reject unknown keys instead of silently ignoring them."""
    model_config = ConfigDict(extra="forbid")


class TuneRequest(Strict):
    freq_khz: float = Field(ge=MIN_KHZ, le=MAX_KHZ)
    mode: SpotMode | None = None
    split_tx_khz: float | None = Field(default=None, ge=MIN_KHZ, le=MAX_KHZ)


class FreqRequest(Strict):
    freq_hz: int = Field(ge=MIN_HZ, le=MAX_HZ)


class ModeRequest(Strict):
    mode: RigMode


class WatchRequest(Strict):
    call: str = Field(min_length=1, max_length=24)
    remove: bool = False

    @field_validator("call")
    @classmethod
    def _callsign_shape(cls, v: str) -> str:
        v = v.strip().upper()
        if not v or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/-" for c in v):
            raise ValueError("callsign may contain only letters, digits, / and -")
        return v


class ReplyRequest(Strict):
    key: str = Field(min_length=1, max_length=200)


# ---------------------------------------------------------------- config
class RigCfg(Strict):
    backend: Literal["omnirig", "simulator"] | None = None
    rig_number: int | None = Field(default=None, ge=1, le=2)
    poll_ms: int | None = Field(default=None, ge=100, le=5_000)


class ClusterCfg(Strict):
    host: str | None = Field(default=None, max_length=253)
    port: int | None = Field(default=None, ge=1, le=65_535)
    keep_modes: list[str] | None = Field(default=None, max_length=12)
    init_commands: list[str] | None = Field(default=None, max_length=10)
    simulate: bool | None = None


class WsjtxCfg(Strict):
    enabled: bool | None = None
    udp_port: int | None = Field(default=None, ge=1, le=65_535)
    simulate: bool | None = None


class RbnCfg(Strict):
    enabled: bool | None = None
    host: str | None = Field(default=None, max_length=253)
    port: int | None = Field(default=None, ge=1, le=65_535)


class AlertsCfg(Strict):
    enabled: bool | None = None
    notify_atno: bool | None = None
    notify_band: bool | None = None
    notify_mode: bool | None = None
    notify_watch: bool | None = None
    only_my_continent: bool | None = None
    quiet: str | None = Field(default=None, max_length=16)
    sound: Literal["ping", "alarm", "off"] | None = None


class LogSyncCfg(Strict):
    paths: list[str] | None = Field(default=None, max_length=20)
    auto_wsjtx: bool | None = None
    poll_s: int | None = Field(default=None, ge=5, le=3_600)

    @field_validator("paths")
    @classmethod
    def _sane_paths(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return v
        for p in v:
            if len(p) > 512:
                raise ValueError("log file path is too long")
        return v


class LotwCfg(Strict):
    enabled: bool | None = None
    username: str | None = Field(default=None, max_length=64)
    password: str | None = Field(default=None, max_length=256)
    auto_hours: float | None = Field(default=None, ge=1, le=168)
    # Reported by the server, ignored on the way in.
    password_set: bool | None = None


class ConfigPatch(Strict):
    """Only the keys actually sent are applied (see model_dump(exclude_unset))."""
    callsign: str | None = Field(default=None, max_length=16)
    grid: str | None = Field(default=None, max_length=8)
    offline: bool | None = None
    rig: RigCfg | None = None
    cluster: ClusterCfg | None = None
    wsjtx: WsjtxCfg | None = None
    rbn: RbnCfg | None = None
    alerts: AlertsCfg | None = None
    logsync: LogSyncCfg | None = None
    lotw: LotwCfg | None = None

    @field_validator("callsign")
    @classmethod
    def _callsign_shape(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.strip().upper()
        if v and any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/-" for c in v):
            raise ValueError("callsign may contain only letters, digits, / and -")
        return v

    @field_validator("grid")
    @classmethod
    def _grid_shape(cls, v: str | None) -> str | None:
        if v is None:
            return v
        import re
        v = v.strip()
        if not re.fullmatch(r"[A-Ra-r]{2}\d{2}([A-Xa-x]{2})?", v):
            raise ValueError("grid must look like IO95 or IO95rj")
        return v
