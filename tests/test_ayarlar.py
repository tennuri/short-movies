import json

import ayarlar
import dogrula
import kare_uret
import llm
import storyboard
import video_uret
import watcher


def test_uygula_modul_degiskenlerini_kurar(monkeypatch):
    for m, ad in (("llm", "ICERIK_KURALI"), ("llm", "DIL_KURALI"), ("video_uret", "DIL"), ("kare_uret", "KARE_MODELI"),
                  ("dogrula", "SURE_SINIRI"), ("storyboard", "NEGATIF"), ("video_uret", "NEGATIF"),
                  ("storyboard", "SAHNE_MEKANI"), ("video_uret", "AZAMI_KLIP_SN")):
        monkeypatch.setattr(f"{m}.{ad}", getattr(__import__(m), ad))
    kurulan = ayarlar.uygula({"dil": "en", "kare_modeli": "qwen", "hedef_sure": 0, "negatif_ek": "nudity",
                              "icerik_kurallari": "giyinik", "azami_klip_sn": None})
    assert llm.DIL_KURALI == ayarlar.DIL_EN and video_uret.DIL == "en" and llm.ICERIK_KURALI == "giyinik"
    assert kare_uret.KARE_MODELI == "qwen" and dogrula.SURE_SINIRI is False and video_uret.AZAMI_KLIP_SN is None
    assert storyboard.NEGATIF.endswith(", nudity") and video_uret.NEGATIF.endswith(", nudity")
    assert "llm.DIL_KURALI" in kurulan
    ayarlar.uygula({"negatif_ek": "nudity"})  # ikinci uygulama çift eklemez
    assert storyboard.NEGATIF.count("nudity") == 1


def test_bilinmeyen_anahtar():
    assert ayarlar.bilinmeyen({"dil": "en", "kare_modli": "qwen"}) == ["kare_modli"]


def test_gercek_proje_anahtarlari_biliniyor():
    # In His Shadows ve Kaşağı proje.json'larındaki anahtarlar (2026-11-30)
    anahtarlar = ["dizi_id", "kitap", "eser", "yazar", "lisans", "bolum_sayisi", "format", "butce_usd", "azami_token",
                  "parca", "script2shot", "dil", "icerik_kurallari", "video_prompt_eki", "negatif_ek", "sahne_mekani",
                  "kare_modeli", "hedef_sure"]
    assert ayarlar.bilinmeyen(dict.fromkeys(anahtarlar)) == []


def test_watcher_ayarlar_komutu(tmp_path, capsys):
    (tmp_path / "proje.json").write_text(json.dumps({"dizi_id": "t", "kare_modli": "qwen"}), encoding="utf-8")
    assert watcher.main(["ayarlar", str(tmp_path)]) == 0
    cikti = capsys.readouterr().out
    assert "kare_modeli" in cikti and "BİLİNMEYEN" in cikti and "kare_modli" in cikti
