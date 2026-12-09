import copy
import json
from pathlib import Path

import pytest

import bible_guncelle as bg
import watcher

KOK = Path(__file__).resolve().parents[1]
BIBLE = json.loads((KOK / "bible_kasagi.json").read_text(encoding="utf-8"))
PLAN = json.loads((KOK / "plan_kasagi_b1.json").read_text(encoding="utf-8"))

YENI_MEKAN = {"id": "mekan_degirmen", "name": "Değirmen",
              "visual": "An old stone watermill beside the creek, with a mossy wooden wheel, a low slate roof and "
                        "sacks of flour stacked by the open door."}


def plan_ile(degisiklikler, sahne_mekani=None):
    p = copy.deepcopy(PLAN)
    p["bolum_no"] = 2
    p["bible_degisiklikleri"] = degisiklikler
    if sahne_mekani:
        p["sahneler"][0]["mekan_id"] = sahne_mekani
    return p


def sahte_llm(cevaplar):
    cagrilar = []

    def sor(system, user):
        cagrilar.append(user)
        return copy.deepcopy(cevaplar[min(len(cagrilar), len(cevaplar)) - 1]), {}

    sor.cagrilar = cagrilar
    return sor


def test_yeni_mekan_taslagi_ve_uygulama():
    plan = plan_ile([{"tur": "yeni_mekan", "hedef_id": "mekan_degirmen", "aciklama": "Değirmen ilk kez görünür."}],
                    sahne_mekani="mekan_degirmen")
    oneri = bg.oneri_hazirla(plan, BIBLE, sahte_llm([YENI_MEKAN]))
    d = oneri["degisiklikler"][0]
    assert d["sorunlar"] == [] and oneri["engelleyici"] is True
    assert d["yama"][0] == {"islem": "ekle", "alan": "locations", "kayit": YENI_MEKAN}

    yeni, hatalar, _ = bg.uygula(BIBLE, oneri, "tamam")
    assert hatalar == []
    assert yeni["locations"][-1]["id"] == "mekan_degirmen"
    assert yeni["degisiklik_gecmisi"][0]["hedef_id"] == "mekan_degirmen"
    assert "degisiklik_gecmisi" not in BIBLE  # girdi bible değişmez

    # idempotent: ikinci uygulama kayıt çoğaltmaz
    ikinci, hatalar, _ = bg.uygula(yeni, oneri)
    assert hatalar == [] and ikinci == yeni


def test_turkce_taslak_duzeltme_turuna_girer():
    turkce = dict(YENI_MEKAN, visual="Derenin kıyısında eski taş bir değirmen, yosunlu çark ve un çuvalları.")
    sor = sahte_llm([turkce, YENI_MEKAN])
    oneri = bg.oneri_hazirla(plan_ile([{"tur": "yeni_mekan", "hedef_id": "mekan_degirmen", "aciklama": "x"}]),
                             BIBLE, sor)
    assert len(sor.cagrilar) == 2 and "Türkçe" in sor.cagrilar[1]
    assert oneri["degisiklikler"][0]["sorunlar"] == []
    assert oneri["engelleyici"] is False  # bölümde kullanılmıyor


def test_llm_yoksa_taslak_bos_ve_uygulama_reddedilir():
    oneri = bg.oneri_hazirla(plan_ile([{"tur": "yeni_karakter", "hedef_id": "karakter_degirmenci",
                                        "aciklama": "Değirmenci tanıtılır."}]), BIBLE)
    assert oneri["degisiklikler"][0]["sorunlar"]
    _, hatalar, _ = bg.uygula(BIBLE, oneri)
    assert any("şema" in h for h in hatalar)


def test_olum_karakter_durumunu_gunceller():
    kid = BIBLE["characters"][2]["id"]
    oneri = bg.oneri_hazirla(plan_ile([{"tur": "olum", "hedef_id": kid, "aciklama": "Ölür."},
                                       {"tur": "sir_aciga_cikti", "aciklama": "Kaşağıyı kimin kırdığı anlaşılır."}]),
                             BIBLE)
    yeni, hatalar, _ = bg.uygula(BIBLE, oneri)
    assert hatalar == []
    c = next(c for c in yeni["characters"] if c["id"] == kid)
    assert c["durum"] == "olu" and c["olum_bolumu"] == 2
    assert [g["tur"] for g in yeni["degisiklik_gecmisi"]] == ["olum", "sir_aciga_cikti"]


def test_var_olan_kayit_ve_yanlis_kimlik():
    oneri = bg.oneri_hazirla(plan_ile([
        {"tur": "yeni_mekan", "hedef_id": BIBLE["locations"][0]["id"], "aciklama": "zaten var"},
        {"tur": "yeni_karakter", "hedef_id": "mekan_yanlis", "aciklama": "yanlış önek"}]), BIBLE, sahte_llm([{}]))
    assert all(d["yama"] == [] and d["sorunlar"] for d in oneri["degisiklikler"])


# ---------------------------------------------------------------- watcher akışı

@pytest.fixture
def proje(tmp_path, monkeypatch):
    (tmp_path / "bible.json").write_text(json.dumps(BIBLE, ensure_ascii=False), encoding="utf-8")
    import llm
    monkeypatch.setattr(llm, "sor_json", lambda s, u, saglayici=None, **kw: (copy.deepcopy(YENI_MEKAN), {}))
    return tmp_path


def test_watcher_oneri_onay_bekletir_ve_onayla_yazar(proje):
    w = watcher.Watcher(proje)
    plan = plan_ile([{"tur": "yeni_mekan", "hedef_id": "mekan_degirmen", "aciklama": "Değirmen."}],
                    sahne_mekani="mekan_degirmen")
    with pytest.raises(watcher.Eskalasyon):
        watcher.asama_bible_guncelleme(w, BIBLE, plan, 2)
    assert w.asama("b02.bible_guncelleme")["durum"] == "insan_bekliyor"
    assert (proje / "b02" / "bible_oneri.md").exists()
    assert "onay" in (proje / "eskalasyon.md").read_text(encoding="utf-8")
    assert watcher.bible_bekleyen(w, 3) == ["b02.bible_guncelleme"]

    assert watcher.main(["onay", str(proje), "bible", "--bolum", "2", "--not", "ok"]) == 0
    w = watcher.Watcher(proje)
    bible = json.loads((proje / "bible.json").read_text(encoding="utf-8"))
    assert any(l["id"] == "mekan_degirmen" for l in bible["locations"])
    assert (proje / "bible.json.yedek_b02").exists()
    assert w.asama("b02.bible_guncelleme")["durum"] == "tamam"
    assert watcher.bible_bekleyen(w, 3) == []
    assert watcher.asama_bible_guncelleme(w, BIBLE, plan, 2)["locations"][-1]["id"] == "mekan_degirmen"


def test_watcher_engellemeyen_oneri_bolumu_durdurmaz_ve_ret(proje):
    w = watcher.Watcher(proje)
    plan = plan_ile([{"tur": "durum_degisikligi", "hedef_id": BIBLE["characters"][0]["id"], "aciklama": "Korkar."}])
    assert watcher.asama_bible_guncelleme(w, BIBLE, plan, 2) == BIBLE
    assert w.asama("b02.bible_guncelleme")["durum"] == "insan_bekliyor"
    assert watcher.main(["onay", str(proje), "bible", "--bolum", "2", "--reddet"]) == 0
    assert watcher.Watcher(proje).asama("b02.bible_guncelleme")["durum"] == "atlandi"
    assert json.loads((proje / "bible.json").read_text(encoding="utf-8")) == BIBLE


def test_watcher_otomatik_onay(proje):
    (proje / "proje.json").write_text(json.dumps({"bible_otomatik_onay": True}), encoding="utf-8")
    w = watcher.Watcher(proje)
    plan = plan_ile([{"tur": "yeni_mekan", "hedef_id": "mekan_degirmen", "aciklama": "Değirmen."}],
                    sahne_mekani="mekan_degirmen")
    bible = watcher.asama_bible_guncelleme(w, BIBLE, plan, 2)
    assert bible["locations"][-1]["id"] == "mekan_degirmen"
    assert w.asama("b02.bible_guncelleme")["durum"] == "tamam"


def test_degisikliksiz_plan(proje):
    w = watcher.Watcher(proje)
    assert watcher.asama_bible_guncelleme(w, BIBLE, plan_ile([]), 2) == BIBLE
    assert w.asama("b02.bible_guncelleme")["durum"] == "tamam"
