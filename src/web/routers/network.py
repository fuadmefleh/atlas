"""Network page: devices on the LAN, DNS activity, and alerts."""
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from src.managers import network_monitor as nm
from src.web import adguard
from src.web.auth import require_api_key

router = APIRouter(prefix="/api/chatty/network", tags=["network"], dependencies=[Depends(require_api_key)])

_MAC = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
SERVER_DNS_IP = "192.168.18.145"


class DeviceUpdate(BaseModel):
    label: Optional[str] = None
    known: Optional[bool] = None


def _mac(mac: str) -> str:
    mac = mac.lower()
    if not _MAC.match(mac):
        raise HTTPException(status_code=400, detail="Not a MAC address")
    return mac


@router.get("/overview")
async def overview():
    devices = nm.list_devices()
    dns = None
    dns_error = None
    try:
        dns = await adguard.overview()
    except adguard.AdGuardError as e:
        dns_error = str(e)
    per_ip = (dns or {}).get("client_queries", {})
    for d in devices:
        d["dns_queries"] = per_ip.get(d["ip"])
    # "Using AdGuard" = any device other than this server has made lookups.
    using = [ip for ip in per_ip if ip not in (SERVER_DNS_IP, "127.0.0.1")]
    return {
        "devices": devices,
        "alerts": nm.recent_alerts(),
        "last_sweep": nm.last_sweep(),
        "learning_until": nm.learning_until(),
        "dns": dns and {k: v for k, v in dns.items() if k != "client_queries"},
        "dns_error": dns_error,
        "dns_server_ip": SERVER_DNS_IP,
        "devices_using_dns": len(using),
    }


@router.patch("/devices/{mac}")
def update_device(mac: str, body: DeviceUpdate):
    if not nm.update_device(_mac(mac), label=body.label, known=body.known):
        raise HTTPException(status_code=404, detail="No such device")
    return {"ok": True}


@router.delete("/devices/{mac}")
def forget_device(mac: str):
    if not nm.forget_device(_mac(mac)):
        raise HTTPException(status_code=404, detail="No such device")
    return {"ok": True}


@router.get("/devices/{mac}/dns")
async def device_dns(mac: str):
    mac = _mac(mac)
    dev = next((d for d in nm.list_devices() if d["mac"] == mac), None)
    if dev is None:
        raise HTTPException(status_code=404, detail="No such device")
    try:
        return await adguard.client_dns(dev["ip"])
    except adguard.AdGuardError as e:
        raise HTTPException(status_code=503, detail=str(e))


@router.post("/sweep")
async def sweep_now():
    return await nm.run_cycle()
