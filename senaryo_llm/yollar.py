"""Makineye özgü araç yolları: ortam değişkeni > PATH > işletim sistemine göre bilinen yerler.

Yollar projeye değil makineye bağlı olduğu için proje.json'da değil ortam değişkenlerinde durur:

    BLENDER_YOLU      Blender çalıştırılabilir dosyası (previz)
    BALONCUK_FONTU    isim baloncuğu için .ttf (son kurgu)
    TARAYICI_YOLU     storyboard PNG'si için Chrome/Edge/Chromium
    COMFY_MODEL_KOK   pod'da ComfyUI models klasörü (ses_uret.kurulum_komutu)

Bulunamayınca hata mesajı hangi değişkenin ayarlanacağını söyler.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

BLENDER_ADAYLARI = [
    r"F:\Blender\blender.exe",  # kullanıcının bilgisayarı (2026-11)
    r"C:\Program Files\Blender Foundation\Blender\blender.exe",
    "/Applications/Blender.app/Contents/MacOS/Blender",
]
FONT_ADAYLARI = [
    "C:/Windows/Fonts/arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]
TARAYICI_ADAYLARI = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]
TARAYICI_KOMUTLARI = ["chrome", "google-chrome", "chromium", "chromium-browser", "msedge"]
COMFY_MODEL_KOK = "/workspace/runpod-slim/ComfyUI/models"


def _bul(degisken: str, komutlar: list[str], adaylar: list[str]) -> Path | None:
    if os.environ.get(degisken):
        return Path(os.environ[degisken])
    for k in komutlar:
        if yol := shutil.which(k):
            return Path(yol)
    return next((Path(a) for a in adaylar if Path(a).exists()), None)


def blender() -> Path:
    yol = _bul("BLENDER_YOLU", ["blender"], BLENDER_ADAYLARI)
    if not yol or not yol.exists():
        raise RuntimeError(f"Blender bulunamadı ({yol or 'PATH ve bilinen yerler'}); BLENDER_YOLU ortam değişkenini ayarla")
    return yol


def baloncuk_fontu() -> Path:
    yol = _bul("BALONCUK_FONTU", [], FONT_ADAYLARI)
    if not yol or not yol.exists():
        raise RuntimeError("isim baloncuğu fontu bulunamadı; BALONCUK_FONTU ortam değişkenine bir .ttf yolu yaz")
    return yol


def tarayici() -> Path | None:
    yol = _bul("TARAYICI_YOLU", TARAYICI_KOMUTLARI, TARAYICI_ADAYLARI)
    return yol if yol and yol.exists() else None


def comfy_model_kok() -> str:
    return os.environ.get("COMFY_MODEL_KOK", COMFY_MODEL_KOK)
