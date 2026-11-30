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
