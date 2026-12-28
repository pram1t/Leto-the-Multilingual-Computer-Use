"""The master volume, set directly instead of hunting for a slider."""
from __future__ import annotations

import ctypes
from ctypes import POINTER, c_float, c_int, c_uint, c_void_p
from ctypes.wintypes import BOOL, DWORD

import comtypes
from comtypes import COMMETHOD, GUID, HRESULT, IUnknown


class _Volume(IUnknown):
    _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
    _methods_ = [
        COMMETHOD([], HRESULT, "RegisterControlChangeNotify", (["in"], c_void_p)),
        COMMETHOD([], HRESULT, "UnregisterControlChangeNotify", (["in"], c_void_p)),
        COMMETHOD([], HRESULT, "GetChannelCount", (["out"], POINTER(c_uint))),
        COMMETHOD([], HRESULT, "SetMasterVolumeLevel", (["in"], c_float), (["in"], c_void_p)),
        COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar", (["in"], c_float), (["in"], c_void_p)),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], POINTER(c_float))),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], POINTER(c_float))),
        COMMETHOD([], HRESULT, "SetChannelVolumeLevel", (["in"], c_uint), (["in"], c_float), (["in"], c_void_p)),
        COMMETHOD([], HRESULT, "SetChannelVolumeLevelScalar", (["in"], c_uint), (["in"], c_float), (["in"], c_void_p)),
        COMMETHOD([], HRESULT, "GetChannelVolumeLevel", (["in"], c_uint), (["out"], POINTER(c_float))),
        COMMETHOD([], HRESULT, "GetChannelVolumeLevelScalar", (["in"], c_uint), (["out"], POINTER(c_float))),
        COMMETHOD([], HRESULT, "SetMute", (["in"], BOOL), (["in"], c_void_p)),
        COMMETHOD([], HRESULT, "GetMute", (["out"], POINTER(BOOL))),
    ]


class _Device(IUnknown):
    _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    _methods_ = [
        COMMETHOD([], HRESULT, "Activate", (["in"], POINTER(GUID)), (["in"], DWORD), (["in"], c_void_p),
                  (["out"], POINTER(POINTER(IUnknown)))),
    ]


class _Devices(IUnknown):
    _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    _methods_ = [
        COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], c_int), (["in"], DWORD), (["out"], POINTER(c_void_p))),
        COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], c_int), (["in"], c_int),
                  (["out"], POINTER(POINTER(_Device)))),
    ]


def _control():
    devices = comtypes.CoCreateInstance(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), _Devices)
    speakers = devices.GetDefaultAudioEndpoint(0, 1)  # what plays sound, for media
    return speakers.Activate(ctypes.byref(_Volume._iid_), 23, None).QueryInterface(_Volume)


def adjust(level: int | None, change: int | None, mute: bool | None) -> tuple[int, bool]:
    """Call on a thread with COM started. Returns what it is afterwards: (0..100, muted)."""
    control = _control()
    if change is not None and level is None:
        level = round(control.GetMasterVolumeLevelScalar() * 100) + change
    if level is not None:
        level = min(max(level, 0), 100)
        control.SetMasterVolumeLevelScalar(level / 100, None)
        if mute is None and level > 0 and (change is None or change > 0):
            mute = False  # louder must be heard
    if mute is not None:
        control.SetMute(mute, None)
    return round(control.GetMasterVolumeLevelScalar() * 100), bool(control.GetMute())
