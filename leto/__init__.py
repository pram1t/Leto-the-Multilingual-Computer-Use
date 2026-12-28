import platform as _platform


def _no_wmi(*_):
    raise OSError("not asked")


# Libraries ask Python which Windows this is, mss before every picture, and Python asks WMI, which on some computers
# hangs for minutes. Without it Python takes the same answer from Windows itself.
_platform._wmi_query = _no_wmi
