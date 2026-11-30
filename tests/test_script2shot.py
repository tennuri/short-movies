"""script2shot kural katmanı ve satır biçimi: GPU ve model yok."""
import kurallar
import v3_bicim as B

FOUNTAIN = """INT. KITCHEN - NIGHT

ANNA (30s) sits alone. INSERT the phone screen.

TOM (CONT'D)
(quietly)
You didn't pick up.

ANNA
I know."""


def test_fountain_satirlari_diyalogu_ad_metin_yapar():
    s = B.fountain_satirlari(FOUNTAIN)
    assert s[0] == "INT. KITCHEN - NIGHT"
    assert s[2] == "TOM: (quietly) You didn't pick up." and s[3] == "ANNA: I know."


def test_ad_norm():
    assert B.ad_norm("TOM CONT'D") == "TOM"   # 2026-11-30: \b yerine geri silme karakteri vardı
    assert B.ad_norm("ANNA (V.O.)") == "ANNA"


def test_istem_numarali_ve_sayili():
    i = B.istem_yaz(["a", "b"], 5)
    assert "using 5 shots." in i and i.endswith("[1] a\n[2] b")


def test_hedef_cekim_sayisi_sinirli():
    assert kurallar.hedef_cekim_sayisi("x " * 10) == 4
    assert kurallar.hedef_cekim_sayisi("x " * 120) == 10
    assert kurallar.hedef_cekim_sayisi("x " * 1000) == 30


def test_gece_sahnesinde_gun_isigi_duzelir():
    shots = [{"lighting_type": "Daylight"}, {"lighting_type": "Moonlight"}]
    assert kurallar.isik_duzelt(shots, FOUNTAIN) == 1
    assert shots[0]["lighting_type"] == "Artificial light"   # iç mekân


def test_insert_talimati_eklenir():
    shots = [{"shot_size": "Medium", "shot_framing": "Single"}]
    eklenen = kurallar.talimat_ekle(shots, FOUNTAIN)
    assert len(eklenen) == 1 and any(s.get("shot_framing") == "Insert" for s in shots)


def test_kisi_duzelt_yabanci_adi_atar_bos_kadraji_doldurur():
    satirlar = B.fountain_satirlari(FOUNTAIN)
    j = {"beats": [{"lines": [1, 4], "shots": [{"shot_framing": "Single", "in_frame": ["BOB"]},
                                               {"shot_framing": "Two shot", "in_frame": []}]}]}
    r = kurallar.kisi_duzelt(j, satirlar)
    assert r["atilan"] == ["BOB"]
    tekli, ikili = j["beats"][0]["shots"]
    assert len(tekli["in_frame"]) == 1 and sorted(ikili["in_frame"]) == ["ANNA", "TOM"]


def test_beatlere_bol_sirali():
    beats = B.beatlere_bol(4, [1, 2, 3], [(2, {1}), (4, {3})])
    assert [b[1] for b in beats] == [[1], [2], [3]] and beats[0][0][0] == 1 and beats[-1][0][1] == 4
