import json
import multishot


def _sh(n, sure, scene="S01", **kw):
    d = {"shot": n, "scene": scene, "characters": ["k1"], "size": "medium shot", "angle": "eye level",
         "movement": "static", "action": f"The boy does thing {n}.", "lighting": "soft daylight", "audio": "straw rustling",
         "dialogue": None, "duration_s": sure, "lip_sync": False}
    d.update(kw)
    return d


BIBLE = {"characters": [{"id": "k1", "name": "Ali", "visual": "A nine-year-old boy with short dark hair, wearing a vest and boots, knees dusty."}]}


def test_gruplama_sure_ve_sahne(monkeypatch):
    monkeypatch.setattr(multishot, "AYNI_KURULUM", False)  # yalnız süre/sahne/plan sınırı
    shots = [_sh(1, 4), _sh(2, 4), _sh(3, 4), _sh(4, 3, scene="S02")]
    g = multishot.gruplar(shots)
    assert [[s["shot"] for s in x] for x in g] == [[1, 2, 3], [4]]
    assert len(multishot.gruplar([_sh(i, 1) for i in range(1, 8)])[0]) == multishot.AZAMI_PLAN_GRUPTA


def test_prompt_biçimi():
    p = multishot.prompt_olustur([_sh(1, 4), _sh(2, 4, size="close-up")], BIBLE, "a dim stable")
    assert "A hard cut transitions to a close-up" in p and p.count("Ali is") == 1 and p.endswith("straw rustling.")
    assert "vest" not in p and "Ali is a nine-year-old boy" in p  # kıyafet envanteri atılır


def test_replik_metni_prompta_girmez():
    d = {"speaker": "k1", "line": "Merhaba dünya", "ton": "x"}
    p = multishot.prompt_olustur([_sh(1, 4, dialogue=d, lip_sync=True)], BIBLE)
    assert "Merhaba" not in p and "speaks" in p


def test_uzun_prompt_grubu_boler(monkeypatch):
    monkeypatch.setattr(multishot, "AZAMI_PROMPT_KELIME", 40)
    out = multishot.olustur({"shots": [_sh(i, 3, action="The boy walks across the whole dim stable toward the old man slowly.") for i in range(1, 5)]}, BIBLE)
    assert len(out) > 1 and sum(len(g["shots"]) for g in out) == 4


def test_turkce_ad_ingilizce_olur():
    bible = {"characters": [{"id": "k1", "name": "Anlatıcı", "visual": "An eight-year-old child with dark hair, wearing a vest."}]}
    assert "the child is an eight-year-old child with dark hair" in multishot.prompt_olustur([_sh(1, 3)], bible)


def test_kurgu_multishot_klibi_planlara_bolunur(tmp_path):
    import json
    import subprocess

    import kurgu

    klipler = tmp_path / "klipler"
    klipler.mkdir()
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=10:r=24",
                    str(klipler / "grup_01.mp4")], check=True)
    (klipler / "multishot.json").write_text(json.dumps({"gruplar": {"1": {"grup": 1, "shots": [1, 2]}}}), encoding="utf-8")
    shots = [_sh(1, 4), _sh(2, 6), _sh(3, 3)]
    s = kurgu.multishot_uygula(shots, klipler)
    assert abs(s[0]["duration_s"] - 4) < 0.05 and abs(s[1]["klip_bas_s"] - 4) < 0.05 and "_klip" not in s[2]
    assert kurgu.kaynak_bul(s[1], klipler, None, None)[0] == "klip"


def test_uret_multishot_dry_run(tmp_path):
    import video_uret

    shots = {"dizi_id": "d", "ep": 1, "shots": [_sh(1, 4), _sh(2, 4)]}
    r = video_uret.uret_multishot(shots, BIBLE, tmp_path, dry_run=True)
    wf = json.loads((tmp_path / "grup_01_workflow.json").read_text(encoding="utf-8"))
    assert r["gruplar"]["1"]["durum"] == "dry-run" and r["gruplar"]["1"]["boyut"] == [704, 1280]
    assert any(n["inputs"].get("value") == 1280 for n in wf.values())
    assert "Vertical 9:16" in r["gruplar"]["1"]["prompt"] and r["gruplar"]["1"]["prompt"].count("Vertical 9:16") == 1


def test_zamir_ve_anlatici_duzeltilir():
    bible = {"characters": [{"id": "k1", "name": "Anlatıcı", "visual": "An eight-year-old boy with dark hair, wearing a vest."}]}
    p = multishot.prompt_olustur([_sh(1, 3, action="The narrator lifts her chin toward the comb.")], bible)
    assert "The child lifts his chin" in p


def test_replik_ingilizce_tirnakli_prompta_girer():
    d = {"speaker": "k1", "line": "Merhaba dünya", "ton": "x"}
    p = multishot.prompt_olustur([_sh(1, 4, dialogue=d, lip_sync=True)], BIBLE, None, {"Merhaba dünya": "Hello world"})
    assert 'Ali says in English "Hello world"' in p and "Merhaba" not in p


def test_replik_icsesse_ekran_disi_ses():
    d = {"speaker": "k1", "line": "Annem gitti.", "ton": "x"}
    p = multishot.prompt_olustur([_sh(1, 4, dialogue=d, lip_sync=False)], BIBLE, None, {"Annem gitti.": "My mother is gone."})
    assert 'a voice off-screen says in English "My mother is gone."' in p


def test_ceviri_onbellek_ve_llm(tmp_path, monkeypatch):
    import ceviri
    import llm

    cagri = []

    def sahte(sistem, kullanici, saglayici="x", **kw):
        cagri.append(kullanici)
        return {"ceviriler": [{"tr": "Merhaba.", "en": 'Hello "friend".'}]}, {}

    monkeypatch.setattr(llm, "sor_json", sahte)
    bolum = {"shots": [{"dialogue": {"speaker": "a", "line": "Merhaba.", "ton": ""}, "voiceover": ""}]}
    yol = tmp_path / "replik_en.json"
    assert ceviri.uret(bolum, yol)["Merhaba."] == "Hello 'friend'."
    ceviri.uret(bolum, yol)
    assert len(cagri) == 1  # ikinci çağrı önbellekten


def test_konusma_dizisi_gruplar_arasinda_bolunmez(monkeypatch):
    monkeypatch.setattr(multishot, "AYNI_KURULUM", False)
    d = {"speaker": "k1", "line": "x", "ton": ""}
    shots = [_sh(1, 4), _sh(2, 4), _sh(3, 3, dialogue=d), _sh(4, 3, dialogue=d), _sh(5, 3, dialogue=d)]
    g = [[s["shot"] for s in x] for x in multishot.gruplar(shots, azami_sn=11)]
    assert g == [[1, 2], [3, 4, 5]]


def test_sahne_duzeni_prompta_girer():
    p = multishot.prompt_olustur([_sh(1, 4)], BIBLE, None, None, {"S01": "Ali stands two paces in front of the door."})
    assert "Staging at the start of this clip: Ali stands two paces in front of the door." in p


def test_konusmada_cok_genis_plan_yakinlasir():
    d = {"speaker": "k1", "line": "x", "ton": ""}
    p = multishot.prompt_olustur([_sh(1, 4, size="extreme wide shot", dialogue=d)], BIBLE)
    assert "Medium shot at eye level" in p and "extreme wide" not in p


def test_devam_karesi_son_kareyi_cikarir(tmp_path):
    import subprocess

    import video_uret

    klip = tmp_path / "g.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=64x64:d=2:r=24", str(klip)], check=True)
    assert video_uret.son_kare(klip, tmp_path / "k.png").stat().st_size > 0


def test_tek_planlik_gruplar_birlesir():
    shots = [{"shot": i, "scene": "S01", "duration_s": 3, "dialogue": None} for i in (1, 2, 3)]
    shots[1]["scene"] = "S02"  # ortadaki ayrı sahne: birleşmemeli
    g = multishot.gruplar(shots)
    assert [len(x) for x in g] == [1, 1, 1]
    mk = lambda i, sc="S01": {"shot": i, "scene": sc, "duration_s": 3}  # noqa: E731
    cikis = multishot._tekleri_birlestir([[mk(1), mk(2)], [mk(3)], [mk(4, "S02")]], 12, 4)
    assert [[x["shot"] for x in g] for g in cikis] == [[1, 2, 3], [4]]


def test_devam_ortak_karakterle():
    a = {"characters": ["boy", "dad"]}
    assert multishot.devam_uyar(a, {"characters": ["dad"]})
    assert not multishot.devam_uyar(a, {"characters": ["hasan"]})
    assert multishot.devam_uyar({}, {})


def test_uc_nokta_replikte_korunur():
    assert 'says in English "Let me see..."' in multishot.duzelt('x says in English "Let me see...". Next.', [])


def test_duzen_bul_en_yakin_onceki_grup():
    d = {"S01": "genel", "S01#1": "bir", "S01#13": "uc", "S02#1": "iki"}
    assert multishot.duzen_bul(d, "S01", 1) == "bir"
    assert multishot.duzen_bul(d, "S01", 12) == "bir"
    assert multishot.duzen_bul(d, "S01", 14) == "uc"
    assert multishot.duzen_bul({"S01": "genel"}, "S01", 5) == "genel"
    assert multishot.duzen_bul(None, "S01", 1) is None


def test_ayni_kurulum_disindaki_planlar_ayri_klip():
    d = {"speaker": "k1", "line": "x", "ton": ""}
    # Repliksiz, farklı satırlardaki eylemler (Kaşağı grup 13: ara / kapıyı it / odaya gir) ayrı klip
    eylemler = [_sh(i, 2, kaynak_satirlar=[i]) for i in (1, 2, 3)]
    assert [len(x) for x in multishot.gruplar(eylemler)] == [1, 1, 1]
    # Aynı satırın iki açısı ve konuşma bir arada kalır
    ayni_an = [_sh(1, 2, kaynak_satirlar=[1]), _sh(2, 2, kaynak_satirlar=[1]), _sh(3, 2, kaynak_satirlar=[2], dialogue=d)]
    assert [len(x) for x in multishot.gruplar(ayni_an)] == [3]
    # Sahneye yeni giren kişi yeni klip açar; insert tek başına
    giris = [_sh(1, 2, dialogue=d), _sh(2, 2, dialogue=d, characters=["k1", "k2"])]
    assert [len(x) for x in multishot.gruplar(giris)] == [1, 1]
    ins = [_sh(1, 2, dialogue=d), _sh(2, 2, size="insert", dialogue=d)]
    assert [len(x) for x in multishot.gruplar(ins)] == [1, 1]


def test_ekran_yonu_prompta_girer():
    bible = {"characters": BIBLE["characters"] + [{"id": "k2", "name": "Dadaruh", "visual": "An old stableman."}]}
    sh = _sh(1, 3, characters=["k1", "k2"], ekran_yonu={"taraf": {"k1": "left", "k2": "right"}})
    p = multishot.prompt_olustur([sh], bible)
    assert "Ali stays on the left side of the frame facing right, Dadaruh on the right side facing left" in p


def test_kurgu_sinirlari_gercek_kesmeye_oturur(tmp_path):
    import json
    import subprocess

    import kurgu

    klipler = tmp_path / "klipler"
    klipler.mkdir()
    # 3 sn siyah + 5 sn beyaz: tek gerçek kesme 3. saniyede; plan sınırı 4. saniyede planlanmış
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=3:r=24",
                    "-f", "lavfi", "-i", "color=c=white:s=64x64:d=5:r=24", "-filter_complex", "[0][1]concat=n=2:v=1",
                    str(klipler / "grup_01.mp4")], check=True)
    (klipler / "multishot.json").write_text(json.dumps({"gruplar": {"1": {"grup": 1, "shots": [1, 2]}}}), encoding="utf-8")
    s = kurgu.multishot_uygula([_sh(1, 4), _sh(2, 4)], klipler)
    assert abs(s[0]["duration_s"] - 3) < 0.1 and abs(s[1]["klip_bas_s"] - 3) < 0.1 and "_sikisik" not in s[0]
    assert not kurgu.sikisik_uyarilari(s)


def test_kurgu_kesmesiz_grup_sikisik_raporlanir(tmp_path):
    import kurgu

    klipler = tmp_path / "klipler"
    klipler.mkdir()
    (klipler / "grup_01.mp4").write_bytes(b"x")
    (klipler / "multishot.json").write_text(json.dumps({"gruplar": {"1": {"grup": 1, "shots": [1, 2, 3]}}}), encoding="utf-8")
    import pytest

    mp = pytest.MonkeyPatch()
    mp.setattr(kurgu, "klip_suresi_s", lambda y: 9.0)
    try:
        s = kurgu.multishot_uygula([_sh(1, 3), _sh(2, 3), _sh(3, 3)], klipler, kesme_bul=lambda y: [2.9])
    finally:
        mp.undo()
    assert all(x.get("_sikisik") for x in s) and "grup 1" in kurgu.sikisik_uyarilari(s)[0]
    assert abs(s[1]["klip_bas_s"] - 2.9) < 0.01  # bulunan tek kesme yine de kullanılır


def test_sinirlari_oturt_sira_ve_yakalama():
    import kurgu

    assert kurgu.sinirlari_oturt([3.0, 6.0], [2.5, 6.8]) == ([2.5, 6.8], 2)
    assert kurgu.sinirlari_oturt([3.0, 6.0], [9.0]) == ([3.0, 6.0], 0)
