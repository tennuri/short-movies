"""Jüri kararları, kurgu kararı, müzik planı ve JSON ayıklama: saf fonksiyonlar."""
import pytest

import juri1
import juri2
import kurgu_duzelt
import llm
import muzik_yonetmeni


def _juri1(p):
    return {"puanlar": {j: {"puan": v, "gerekce": ""} for j, v in p.items()}, "sorunlar": [],
            "duzeltme_onerisi": "fix"}


def test_juri1_onay():
    k = juri1.karar(_juri1({"karakter": 9, "mekan": 8, "hikaye": 8, "teknik": 8}), juri1.VARSAYILAN_AGIRLIK)
    assert k["karar"] == "onay"


def test_juri1_veto_yeniden_uret():
    k = juri1.karar(_juri1({"karakter": 4, "mekan": 10, "hikaye": 10, "teknik": 10}), juri1.VARSAYILAN_AGIRLIK)
    assert k["karar"] == "yeniden_uret" and k["veto"] == ["karakter"] and k["geri_bildirim"] == "fix"


def test_juri1_azami_denemede_insana():
    k = juri1.karar(_juri1({"karakter": 4, "mekan": 10, "hikaye": 10, "teknik": 10}), juri1.VARSAYILAN_AGIRLIK,
                    deneme=juri1.AZAMI_DENEME)
    assert k["karar"] == "insana"


def test_juri1_ornek_ret(oku):
    k = juri1.karar(oku("cikti_juri1_shot15.json"), juri1.VARSAYILAN_AGIRLIK)
    assert k["karar"] == "yeniden_uret" and k["agirlikli_puan"] == 4.9


def _juri2(hook=8, akicilik=8, son=8, anlasilirlik=8, sorunlar=()):
    return {"hook": hook, "akicilik": akicilik, "son": son, "anlasilirlik": anlasilirlik, "sorunlar": list(sorunlar)}


def test_juri2_onay():
    assert juri2.karar(_juri2(), None, [])["karar"] == "onay"


def test_juri2_hook_vetosu():
    r = juri2.karar(_juri2(hook=4, akicilik=10, son=10, anlasilirlik=10), None, [])
    assert r["karar"] == "ret" and any("veto" in n for n in r["nedenler"])


def test_juri2_yuksek_sorun_asamaya_gruplanir():
    s = {"bas_s": 0, "son_s": 2, "shots": [3, 1], "asama": "video", "ciddiyet": "yuksek", "sorun": "", "oneri": ""}
    r = juri2.karar(_juri2(), None, [s])
    assert r["karar"] == "ret" and r["yeniden"] == {"video": [1, 3]}


def _bolum():
    return {"shots": [{"shot": n, "start_s": 2.0 * (n - 1), "end_s": 2.0 * n} for n in (1, 2, 3)]}


def test_kurgu_karari_cikar_ve_kirp():
    k = kurgu_duzelt.uygula(_bolum(), {"kesimler": [{"shot": 2, "islem": "cikar"},
                                                   {"shot": 3, "islem": "kirp", "bas_s": 0.5, "sure_s": 1.0}]})
    assert [s["shot"] for s in k["shots"]] == [1, 3]
    assert k["toplam_s"] == 3.0 and k["shots"][1]["klip_bas_s"] == 0.5


def test_kurgu_kararlari_birlesir():
    b = kurgu_duzelt.birlestir({"kesimler": [{"shot": 1, "islem": "cikar"}, {"shot": 2, "islem": "cikar"}]},
                               {"kesimler": [{"shot": 2, "islem": "kirp", "bas_s": 0, "sure_s": 1}]})
    assert [(k["shot"], k["islem"]) for k in b["kesimler"]] == [(1, "cikar"), (2, "kirp")]


def _muzik(bas, son):
    return {"id": "m1", "bas_s": bas, "son_s": son, "yogunluk": 0.5, "etiketler": "ambient, piano"}


def test_muzik_plani_gecer():
    assert muzik_yonetmeni.dogrula({"muzik": [_muzik(0, 50)], "sfx": []}, 100) == []


def test_muzik_kapsama_siniri():
    # In His Shadows b01: "müzik bölümün %86'ini kaplıyor" hatası
    hatalar = muzik_yonetmeni.dogrula({"muzik": [_muzik(0, 86)], "sfx": []}, 100)
    assert any("kaplıyor" in h for h in hatalar)


@pytest.mark.parametrize("metin", [
    '{"a": 1}',
    'Cevap:\n```json\n{"a": 1}\n```',
    '{"a": 1}\n{"b": 2}',          # 2026-11-30 previz jürisi: ikinci nesne
    'Tamam. {"a": 1} Bitti.',
])
def test_json_ayikla(metin):
    assert llm.json_ayikla(metin) == {"a": 1}


def test_json_ayikla_nesne_yok():
    with pytest.raises(ValueError):
        llm.json_ayikla("JSON yok")


def test_juri1_degerlendir_llm_py_uzerinden(oku, tmp_path, monkeypatch):
    """1. jüri tek yoldan (llm.sor_json) model çağırır; kareler ffmpeg ile çıkarılır."""
    import subprocess

    video = tmp_path / "klip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=144x256:rate=24:duration=2",
                    "-pix_fmt", "yuv420p", str(video)], check=True)
    cagrilar = []

    def sahte_sor_json(system, user, saglayici, gorseller=None, **kw):
        cagrilar.append((saglayici, len(gorseller or [])))
        return oku("cikti_juri1_shot15.json"), {"saglayici": saglayici, "model": "sahte", "sure_sn": 0.1}

    monkeypatch.setattr(llm, "sor_json", sahte_sor_json)
    shots = [{"shot": 15, "scene": "S01", "duration_s": 2, "action": "x", "characters": []}]
    r = juri1.degerlendir(shots, {"characters": [], "locations": []}, video, kare_klasoru=tmp_path / "k",
                          saglayici="deepseek")
    assert cagrilar == [("deepseek", juri1.KARE_SAYISI)]
    assert r["karar"] == "yeniden_uret" and r["model_bilgi"]["model"] == "sahte"


def test_klip_suresi_azami(monkeypatch):
    import video_uret

    monkeypatch.setattr(video_uret, "AZAMI_KLIP_SN", 12)
    assert video_uret.klip_suresi({"duration_s": 1.2}) == 2
    assert video_uret.klip_suresi({"duration_s": 7.3}) == 8
    assert video_uret.klip_suresi({"duration_s": 20}) == 12
    monkeypatch.setattr(video_uret, "AZAMI_KLIP_SN", None)
    assert video_uret.klip_suresi({"duration_s": 20}) == 20


def test_kisa_klip_plan_suresine_uzatilir(tmp_path):
    """Klip plandan 5 sn'den fazla kısaysa görüntü erken bitiyordu (tpad stop_duration=5)."""
    import subprocess

    import kurgu

    klip, cikti = tmp_path / "k.mp4", tmp_path / "o.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=144x256:rate=24:duration=2",
                    "-pix_fmt", "yuv420p", str(klip)], check=True)
    kurgu.klip_parcasi(klip, 10.0, cikti)
    sureler = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=duration", "-of", "csv=p=0",
                              str(cikti)], capture_output=True, text=True, check=True).stdout.split()
    assert all(abs(float(s) - 10.0) < 0.1 for s in sureler)


def test_yeniden_uretimde_juri_notu_prompta_girer_tohum_degisir(tmp_path, monkeypatch):
    import json

    import video_uret

    monkeypatch.setattr(video_uret, "DIL", "tr")
    sh = {"shot": 1, "size": "Close", "angle": "Eye", "movement": "Static", "action": "Ayşe bakar.", "characters": [],
          "duration_s": 3, "scene": "S01", "location": "L1"}
    veri = {"dizi_id": "t", "ep": 1, "shots": [sh]}
    r = video_uret.uret(veri, {"characters": [], "locations": []}, tmp_path, dry_run=True,
                        duzeltme={1: "yüz değişti"}, tur={1: 2})
    k = r["klipler"]["1"]
    assert "yüz değişti" in k["prompt"] and k["yeniden_uretim"] == 2
    ilk = json.loads((tmp_path / "shot_01_workflow.json").read_text(encoding="utf-8"))
    r0 = video_uret.uret(veri, {"characters": [], "locations": []}, tmp_path / "b", dry_run=True)
    ilk0 = json.loads((tmp_path / "b" / "shot_01_workflow.json").read_text(encoding="utf-8"))
    assert ilk != ilk0 and "yeniden_uretim" not in r0["klipler"]["1"]
