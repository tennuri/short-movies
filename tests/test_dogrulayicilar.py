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


def test_shot_action_kadraj_disi_olaya_atif_hata(oku):
    cevap = oku("cikti_shot_S02.json")
    cevap["shots"][1]["action"] = "At the scream, Elif turns toward the door."
    hatalar, _ = shot_list.dogrula_shot(cevap, oku("ornek_sahne_S02.json"))
    assert any("kadraj dışı" in h for h in hatalar)


def test_shot_cok_aksiyon_tek_planda_hata(oku):
    sahne = oku("ornek_sahne_S02.json")
    cevap = oku("cikti_shot_S02.json")
    aksiyonlar = [s["satir_no"] for s in sahne["satirlar"] if s["tip"] == "aksiyon"]
    assert len(aksiyonlar) >= 3, "örnek sahnede en az 3 aksiyon satırı olmalı"
    cevap["shots"][0]["kaynak_satirlar"] = aksiyonlar[:3]
    hatalar, _ = shot_list.dogrula_shot(cevap, sahne)
    assert any("aksiyon satırı tek planda" in h for h in hatalar)


def test_shot_planlari_senaryo_sirasini_izler(oku):
    """In His Shadows S01: 9→[14,15] sonra 10→[12,13,16]; replikler sırasız söylendi."""
    cevap = oku("cikti_shot_S02.json")
    cevap["shots"][3]["kaynak_satirlar"] = [1]  # 4. plan 1. satıra geri döner
    hatalar, _ = shot_list.dogrula_shot(cevap, oku("ornek_sahne_S02.json"))
    assert any("geriye gidiyor" in h for h in hatalar)


def test_ekranda_konusan_hic_kadrajda_degilse_hata(oku):
    cevap = oku("cikti_shot_S02.json")
    for sh in cevap["shots"]:
        sh["characters"] = [k for k in sh["characters"] if k != "karakter_elif"]
        sh["lip_sync"] = False if sh["dialogue"] and sh["dialogue"]["speaker"] == "karakter_elif" else sh["lip_sync"]
    hatalar, _ = shot_list.dogrula_shot(cevap, oku("ornek_sahne_S02.json"))
    assert any("hiçbir planın characters alanında yok" in h for h in hatalar)


def test_iskelet_senaryoda_gorunen_karakteri_kadraja_ekler(oku):
    sahne = oku("ornek_sahne_S02.json")
    cevap = {"shots": [{"kaynak_satirlar": [1], "characters": [], "dialogue": None, "lip_sync": False}]}
    iskelet = [{"size": "Wide", "angle": "Eye level", "movement": "Static", "characters": []}]
    shot_list.iskeleti_uygula(cevap, iskelet, sahne)
    assert cevap["shots"][0]["characters"] == ["karakter_elif"]  # satır 1 aksiyonunun öznesi


def test_onceki_sahnenin_son_plani_prompta_girer(oku):
    onceki = {"scene": "S01", "location": "L1", "action": "He holds the file.", "characters": ["karakter_elif"]}
    m = shot_list.prompt_olustur(oku("ornek_sahne_S02.json"), onceki_plan=onceki)
    assert "Önceki sahnenin son planı" in m["user"] and "He holds the file." in m["user"]


def test_shot_sure_kaynak_satir_suresinden_cok_uzatilamaz(oku):
    cevap = oku("cikti_shot_S02.json")
    cevap["shots"][1]["duration_s"] = 14  # tahmini 2 sn
    hatalar, _ = shot_list.dogrula_shot(cevap, oku("ornek_sahne_S02.json"))
    assert any("gereğinden uzatılmış" in h for h in hatalar)


def test_iskelet_ayni_kameralı_ardisik_cekimleri_indirir():
    kamera = {"size": "Medium", "angle": "Eye level", "movement": "Static", "characters": ["a"]}
    sahne = {"satirlar": [{"satir_no": 1, "tip": "aksiyon"}, {"satir_no": 2, "tip": "aksiyon"}]}
    planlar = shot_list.iskelet_duz([{"satirlar": [1, 2], "cekimler": [dict(kamera), dict(kamera), dict(kamera)]}], sahne)
    assert len(planlar) == 1                      # 2 aksiyon satırı bir plana sığar, kopyalar gereksiz
    sahne["satirlar"] += [{"satir_no": n, "tip": "aksiyon"} for n in (3, 4, 5, 6)]
    planlar = shot_list.iskelet_duz([{"satirlar": [1, 6], "cekimler": [dict(kamera)] * 5}], sahne)
    assert len(planlar) == 3                      # 6 aksiyon ≥ 3 plan; fazlası inmez gerekenin altına


def test_shot_action_belirsiz_ozne_hata(oku):
    cevap = oku("cikti_shot_S02.json")
    cevap["shots"][1]["action"] = "A woman's hand slides into the edge of the light."
    hatalar, _ = shot_list.dogrula_shot(cevap, oku("ornek_sahne_S02.json"))
    assert any("belirsiz özne" in h for h in hatalar)


def test_juri1_fazladan_alan_atilir():
    import juri1

    puan = {"puan": 7, "gerekce": "Kare 3: sorun yok, plan tarifine uyuyor.", "kare": 3}
    cevap = {"puanlar": {j: dict(puan) for j in ("karakter", "mekan", "hikaye", "teknik")},
             "sorunlar": [], "duzeltme_onerisi": ""}
    assert juri1.cevabi_dogrula(cevap) == []
    assert "kare" not in cevap["puanlar"]["teknik"]


def test_replik_plani_kisaysa_hata(oku):
    cevap = copy.deepcopy(oku("cikti_shot_S02.json"))
    sh = next(s for s in cevap["shots"] if s["dialogue"])
    sh["duration_s"] = 1.0
    hatalar, _ = shot_list.dogrula_shot(cevap, oku("ornek_sahne_S02.json"))
    assert any("replik ve tepkisi için" in h for h in hatalar)


def test_iskelet_tek_satira_en_cok_iki_plan():
    cam = {"angle": "eye level", "movement": "static", "characters": []}
    iskelet = [{"satirlar": [3, 3], "cekimler": [dict(cam, size=s) for s in
                                                  ("wide shot", "medium shot", "close-up", "insert")]}]
    assert len(shot_list.iskelet_duz(iskelet, None)) <= shot_list.PLAN_BASINA_SATIR


def test_replik_planinda_genis_kadraj_yakinlasir():
    cevap = {"shots": [{"size": "wide shot", "angle": "eye level", "movement": "static", "characters": ["a"],
                        "lip_sync": True, "dialogue": {"speaker": "a", "line": "x", "ton": ""}, "kaynak_satirlar": []}]}
    plan = [{"size": "wide shot", "angle": "eye level", "movement": "static", "characters": ["a"]}]
    assert shot_list.iskeleti_uygula(cevap, plan)["shots"][0]["size"] == "medium close-up"


def test_plan_sahneler_arasi_baglanti_zorunlu():
    import json
    from pathlib import Path

    import dogrula

    plan = json.loads((Path(dogrula.__file__).parent / "ornek_bolum_plani.json").read_text(encoding="utf-8"))
    assert not any("olay_orgusu" in h or "onceki_sahneden" in h for h in dogrula.dogrula(plan)[0])
    plan["olay_orgusu"] = ""
    plan["sahneler"][1]["onceki_sahneden"] = ""
    hatalar = dogrula.dogrula(plan)[0]
    assert any("olay_orgusu eksik" in h for h in hatalar) and any("onceki_sahneden boş" in h for h in hatalar)


def test_iskelet_sahnede_olmayan_karakteri_dusurur():
    sahne = {"satirlar": [{"satir_no": 1, "tip": "aksiyon", "karakter_idler": ["a"], "metin": "x"}]}
    cam = {"size": "medium shot", "angle": "eye level", "movement": "static"}
    iskelet = [{"satirlar": [1, 1], "cekimler": [dict(cam, characters=["a", "b"])]}]
    assert shot_list.iskelet_duz(iskelet, sahne)[0]["characters"] == ["a"]
    cevap = {"shots": [{"size": "x", "angle": "x", "movement": "x", "characters": [], "lip_sync": False,
                        "dialogue": None, "kaynak_satirlar": [1]}]}
    assert shot_list.iskeleti_uygula(cevap, [dict(cam, characters=["a", "b"])], sahne)["shots"][0]["characters"] == ["a"]


def test_previz_omuz_karakteri_onarilir():
    import previz

    shots = {"shots": [{"shot": 1, "size": "over-the-shoulder"}]}
    bl = {"shots": [{"shot": 1, "ozne": "a", "omuz_karakter": "x", "yerlesim": [{"karakter_id": "a"}, {"karakter_id": "b"}]}]}
    assert previz.onar_blocking(bl, shots)["shots"][0]["omuz_karakter"] == "b"


def test_turkce_nesne_adlari_cevrilir():
    c = {"shots": [{"action": "Ali lifts the kaşağı from the sandığın corner near the yemlik.", "lighting": "x", "audio": "kapı slams"}]}
    sh = shot_list.ingilizce_nesne(c)["shots"][0]
    assert "curry comb" in sh["action"] and "chest" in sh["action"] and "manger" in sh["action"]
    assert sh["audio"] == "door slams"
    assert not shot_list.TURKCE_HARF.search(sh["action"])
