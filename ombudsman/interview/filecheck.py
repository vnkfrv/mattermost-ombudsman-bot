"""
Проверка файла до приёма (V3/05 §5): тип по расширению, MIME и первым байтам. Исполняемое
содержимое не принимается под любым именем. Лимиты размера и числа проверяет сценарий.
"""

DANGEROUS_EXT = {
    "exe", "msi", "msp", "com", "bat", "cmd", "scr", "pif", "cpl", "dll", "sys", "ps1", "psm1", "vbs", "vbe", "js", "jse",
    "wsf", "wsh", "hta", "jar", "apk", "ipa", "app", "dmg", "pkg", "deb", "rpm", "sh", "bash", "command", "run", "bin", "lnk",
    "url", "reg", "inf", "iso", "img", "vhd", "chm", "docm", "dotm", "xlsm", "xltm", "xlam", "pptm", "potm", "ppsm",
}
DANGEROUS_MIME = {
    "application/x-msdownload", "application/x-dosexec", "application/x-msi", "application/x-executable",
    "application/x-sharedlib", "application/x-mach-binary", "application/x-sh", "application/x-shellscript",
    "application/java-archive", "application/vnd.android.package-archive", "application/vnd.microsoft.portable-executable",
    "application/hta", "text/javascript", "application/javascript",
}
SIGNATURES = (b"MZ", b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe",
              b"\xca\xfe\xba\xbe", b"#!", b"L\x00\x00\x00\x01\x14\x02\x00")


def is_dangerous(name: str, mime: str, head: bytes | None = None) -> bool:
    ext = name.rsplit(".", 1)[-1].strip().lower() if "." in name else ""
    base = mime.split(";", 1)[0].strip().lower()
    return ext in DANGEROUS_EXT or base in DANGEROUS_MIME or bool(head and head.startswith(SIGNATURES))
