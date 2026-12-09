import copy
import json
from pathlib import Path

from kitap_bible import dogrula_bible, turkce_uyarilari

BIBLE = json.loads((Path(__file__).resolve().parents[1] / "bible_kasagi.json").read_text(encoding="utf-8"))


def test_ornek_bible_temiz():
    assert turkce_uyarilari(BIBLE) == []


def test_karakter_visual_hala_kontrol_ediliyor():
    b = copy.deepcopy(BIBLE)
    b["characters"][0]["visual"] = "Sekiz yaşında, kısa boylu, kestane saçlı bir çocuk; keten gömlek giyiyor."
    assert any(u.startswith(f"{b['characters'][0]['id']}.visual") for u in turkce_uyarilari(b))


def test_mekan_visual_kontrol_ediliyor():
    b = copy.deepcopy(BIBLE)
    b["locations"][0]["visual"] = "Taş ve ahşaptan bir ahır, toprak avlu, sabah ışığı ve saman yığınları."
    _, uyarilar = dogrula_bible(b)
    assert f"{b['locations'][0]['id']}.visual Türkçe görünüyor; video modeli için İngilizce olmalı" in uyarilar


def test_style_kontrol_ediliyor():
    b = copy.deepcopy(BIBLE)
    b["style"] = "Dikey 9:16 sinematik gerçekçilik, sıcak ışık, doğal renkler."
    _, uyarilar = dogrula_bible(b)
    assert any(u.startswith("style Türkçe") for u in uyarilar)
