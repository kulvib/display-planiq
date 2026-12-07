"""The observer compares actual canonical data without exposing private fields."""
from copy import deepcopy
from types import SimpleNamespace
import pytest

from scripts.clientflow_qualification_control_room import compare_projection, SERVICES


def fixture():
    stamp="2026-12-07T10:00:00+00:00"
    boot="same-boot"
    version="1.4.10"
    status={"uptime_seconds":123,"ubuntu_version":"Ubuntu 26.04",
        "network_status":"ok","network_has_connection":True,
        "ntp_enabled":True,"ntp_synchronized":True,"system_timezone":"Europe/Copenhagen",
        "diagnostics_updated_at":stamp,"client_time_utc":stamp,
        "services":{unit:"active" for unit in SERVICES.values()}}
    ubuntu={"state":"known","error":None,"update_count":3,
            "checked_at":stamp,"index_checked_at":stamp}
    firmware={"supported":True,"error":None,"update_count":0,
              "checked_at":stamp,"update_available":False}
    desired=SimpleNamespace(kiosk_url="https://private.example/secret",browser_refresh_interval_sec=900)
    presence=SimpleNamespace(status=SimpleNamespace(status_payload=status),
        system=SimpleNamespace(status_payload={"ubuntu_update_inventory":ubuntu,"firmware":firmware}))
    projection={"client_id":9,"client_version":version,"ubuntu_version":status["ubuntu_version"],
        "uptime":"123","browser_fullscreen":"fullscreen","presence":{"is_online":True},
        "kiosk_url":desired.kiosk_url,"browser_refresh_interval_sec":900,
        "ubuntu_update_inventory":deepcopy(ubuntu),"firmware":{**firmware,"stale":False},
        "ubuntu_updates_available":3,"active_network_ip":"192.0.2.1",
        **{field:"active" for field in SERVICES}}
    for key in ("network_status","network_has_connection","ntp_enabled","ntp_synchronized",
                "system_timezone","diagnostics_updated_at","client_time_utc"):
        projection[key]=status[key]
    for name in ("status","display","system"):
        projection["presence"][name]={"domain":name,"is_online":True,"boot_id":boot,"agent_version":version}
    return projection,presence,desired,{"client_id":9,"version":version,"boot":boot}


def test_exact_projection_returns_only_content_free_support():
    p,presence,desired,kwargs=fixture()
    proof=compare_projection(p,presence,desired,**kwargs)
    assert proof["system_projection_verified"] is True
    assert proof["network_projection_verified"] is True
    assert proof["diagnostics_projection_verified"] is True
    assert proof["configuration_projection_verified"] is True
    assert proof["update_inventory_projection_verified"] is True
    assert proof["browser_ui_verified"] is False
    assert proof["realtime_browser_refresh_verified"] is False
    assert proof["ubuntu_update_count"]==3 and proof["firmware_update_count"]==0
    assert "secret" not in repr(proof) and "192.0.2.1" not in repr(proof)


@pytest.mark.parametrize("key,value",[
    ("client_id",10),("client_version","1.4.9"),("uptime","0"),
    ("browser_fullscreen","unknown"),("network_has_connection",False),
    ("ntp_synchronized",False),("diagnostics_updated_at","2026-12-06T10:00:00+00:00"),
    ("service_remote_desktop_status","inactive"),("kiosk_url","https://wrong.example/"),
    ("browser_refresh_interval_sec",901),("ubuntu_updates_available",0),
])
def test_mismatched_runtime_or_projection_fails_closed(key,value):
    p,presence,desired,kwargs=fixture()
    p[key]=value
    with pytest.raises(ValueError):
        compare_projection(p,presence,desired,**kwargs)


def test_wrong_boot_and_stale_inventory_cannot_be_accepted():
    p,presence,desired,kwargs=fixture()
    p["presence"]["system"]["boot_id"]="other"
    with pytest.raises(ValueError):
        compare_projection(p,presence,desired,**kwargs)
    p,presence,desired,kwargs=fixture()
    p["firmware"]["stale"]=True
    with pytest.raises(ValueError):
        compare_projection(p,presence,desired,**kwargs)
    p,presence,desired,kwargs=fixture()
    p["ubuntu_update_inventory"]["state"]="stale"
    with pytest.raises(ValueError):
        compare_projection(p,presence,desired,**kwargs)
