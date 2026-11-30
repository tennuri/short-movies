"""Doğrulayıcılar repodaki örnek çıktılar üzerinde: LLM çağrısı yok."""
import copy

import dogrula
import dogrula_sahne
import juri1
import kitap_bible
import shot_list
import tur_sapta


def test_ornek_bolum_plani_gecer(oku):
    hatalar, _ = dogrula.dogrula(oku("ornek_bolum_plani.json"))
    assert hatalar == []


def test_sahne_suresi_siniri(oku, monkeypatch):
    plan = oku("plan_kasagi_b1.json")  # sahneler 16–18 sn: kısa format sınırı 20 sn
    monkeypatch.setattr(dogrula, "SURE_SINIRI", True)
    hatalar, _ = dogrula.dogrula(plan)
    assert hatalar and all("tahmini_sure_sn" in h for h in hatalar)
    monkeypatch.setattr(dogrula, "SURE_SINIRI", False)  # proje "hedef_sure": 0
    assert dogrula.dogrula(plan)[0] == []


def test_sahne_senaryolari_gecer(oku):
    plan = oku("ornek_bolum_plani.json")
    for ad in ("ornek_sahne_S02.json", "cikti_S03.json"):
        assert dogrula_sahne.dogrula_sahne(oku(ad), plan)[0] == [], ad


def test_sahne_planda_olmayan_karakter_hata(oku):
    plan = oku("ornek_bolum_plani.json")
    sahne = copy.deepcopy(oku("ornek_sahne_S02.json"))
    diyalog = next(s for s in sahne["satirlar"] if s["tip"] == "diyalog")
    diyalog["karakter_id"] = "karakter_yok_boyle"
    assert dogrula_sahne.dogrula_sahne(sahne, plan)[0]


def test_tur_cevabi_gecer(oku):
    assert tur_sapta.dogrula_tur(oku("cikti_tur.json"), oku("ornek_bolum_plani.json"))[0] == []


def test_tur_ayarlari_uretilir(oku):
    plan = oku("ornek_bolum_plani.json")
    ayar = tur_sapta.ayarlari_uret(oku("cikti_tur.json"), plan, tur_sapta.profilleri_yukle())
    sahne_idler = {s["sahne_id"] for s in ayar["sahneler"]}
    assert sahne_idler <= {s["sahne_id"] for s in plan["sahneler"]}
    for s in ayar["sahneler"]:
        assert abs(sum(s["juri1_agirliklari"].values()) - 1) < 0.02


def test_shot_listesi_gecer(oku):
    assert shot_list.dogrula_shot(oku("cikti_shot_S02.json"), oku("ornek_sahne_S02.json"))[0] == []


def test_shot_listesinde_eksik_replik_hata(oku):
    cevap = copy.deepcopy(oku("cikti_shot_S02.json"))
    for sh in cevap["shots"]:
        sh["dialogue"] = None
    hatalar, _ = shot_list.dogrula_shot(cevap, oku("ornek_sahne_S02.json"))
    assert any("dialogue alanında yok" in h for h in hatalar)


def test_shot_listesinde_turkce_aksiyon_hata(oku):
    cevap = copy.deepcopy(oku("cikti_shot_S02.json"))
    cevap["shots"][0]["action"] = "Elif kapıyı açıyor"
    hatalar, _ = shot_list.dogrula_shot(cevap, oku("ornek_sahne_S02.json"))
    assert any("Türkçe" in h for h in hatalar)


def test_birlestir_zaman_cizelgesi(oku):
    plan = oku("ornek_bolum_plani.json")
    blok = shot_list.video_hazirla(oku("cikti_shot_S02.json"))
    bolum = shot_list.birlestir(plan, [blok])
    shots = bolum["shots"]
    assert [s["shot"] for s in shots] == list(range(1, len(shots) + 1))
    for a, b in zip(shots, shots[1:]):
        assert abs(a["end_s"] - b["start_s"]) < 1e-6


def test_bible_gecer(oku):
    assert kitap_bible.dogrula_bible(oku("bible_kasagi.json"))[0] == []


def test_ses_profilleri(oku):
    profiller = kitap_bible.ses_profilleri(oku("bible_kasagi.json"))
    assert profiller and all("karakter_id" in p or "id" in p for p in profiller)


def test_juri1_cevap_semasi(oku):
    assert juri1.cevabi_dogrula(oku("cikti_juri1_shot15.json")) == []
