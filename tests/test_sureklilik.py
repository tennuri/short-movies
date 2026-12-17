import shot_list
import sureklilik


def _satir(no, tip="aksiyon", kim=(), konusan=None, metin="x", **kw):
    d = {"satir_no": no, "tip": tip, "tahmini_sure_sn": 2}
    if tip == "aksiyon":
        d.update(karakter_idler=list(kim), metin=metin)
    elif tip == "diyalog":
        d.update(karakter_id=konusan, replik=metin, ton="", ses_kaynagi=kw.get("ses", "ekranda"))
    return d


SAHNE = {"sahne_id": "S03", "baslik_satiri": {"ic_dis": "DIS", "mekan_id": "avlu", "zaman": "gunduz"},
         "satirlar": [_satir(1, kim=["cocuk"]), _satir(2, kim=["cocuk"]), _satir(3, kim=["baba"]),
                      _satir(4, "diyalog", konusan="baba", metin="Bunu kim yaptı?"),
                      _satir(5, "diyalog", konusan="cocuk", metin="Hasan."), _satir(6, kim=["dadaruh", "baba"])]}


def _sh(n, kaynak, kim, size="medium shot", angle="eye level", **kw):
    d = {"shot": n, "scene": "S03", "location": "avlu", "characters": kim, "size": size, "angle": angle,
         "movement": "static", "action": "The boy stands by the trough.", "lighting": "sun", "audio": "",
         "dialogue": None, "duration_s": 2.5, "kaynak_satirlar": kaynak, "lip_sync": False}
    d.update(kw)
    return d


def test_sahne_kurulum_planiyla_acilir_ve_acilar_yumusar():
    c = {"shots": [_sh(1, [1], ["cocuk"], size="insert", angle="high angle"),
                   _sh(2, [2], ["cocuk"], angle="top-down"), _sh(3, [2], ["cocuk"], size="insert", angle="low angle")]}
    notlar = sureklilik.uygula(c, SAHNE, None)
    assert c["shots"][0]["size"] == "wide shot" and c["shots"][0]["angle"] == "eye level" and notlar
    assert c["shots"][1]["angle"] == "eye level"          # sert açı yumuşar
    assert c["shots"][2]["angle"] == "low angle"          # insert serbest


def test_ayni_yerde_devam_eden_sahnede_kurulum_zorunlu_degil():
    onceki = {"baslik_satiri": dict(SAHNE["baslik_satiri"])}
    c = {"shots": [_sh(1, [1], ["cocuk"], size="close-up")]}
    sureklilik.uygula(c, SAHNE, onceki)
    assert c["shots"][0]["size"] == "close-up"


def test_girmemis_karakter_kadrajdan_cikar_ve_giris_genis():
    c = {"shots": [_sh(1, [1], ["cocuk"], size="wide shot"), _sh(2, [2], ["cocuk", "dadaruh"]),
                   _sh(3, [3], ["baba", "cocuk"], size="close-up")]}
    sureklilik.uygula(c, SAHNE, None)
    assert c["shots"][1]["characters"] == ["cocuk"]                 # Dadaruh 6. satırda geliyor
    assert c["shots"][2]["size"] == "medium wide shot"              # baba 3. satırda giriyor: giriş okunur


def test_dogrula_ic_ice_plan_ve_uydurma_zaman():
    c = {"shots": [_sh(1, [1, 3], ["cocuk"]), _sh(2, [2], ["cocuk"]),
                   _sh(3, [4], ["baba"], action="Days later, the father walks in.")]}
    h = sureklilik.dogrula(c, SAHNE)
    assert any("senaryo sırasıyla" in x for x in h) and any("zaman atlaması" in x for x in h)
    # aynı anın iki açısı (alt küme) serbest
    assert not sureklilik.dogrula({"shots": [_sh(1, [1, 2], ["cocuk"]), _sh(2, [1, 2], ["cocuk"])]}, SAHNE)


def test_eksen_sabit_ve_bakis_karsiya():
    shots = [_sh(1, [3], ["cocuk", "baba"]), _sh(2, [4], ["baba"]), _sh(3, [5], ["cocuk"]), _sh(4, [5], ["baba", "cocuk"])]
    eksen = sureklilik.ekran_yonu_ekle(shots, SAHNE)
    assert eksen == {"cocuk": "left", "baba": "right"}             # önce giren solda
    assert shots[0]["ekran_yonu"]["taraf"] == shots[3]["ekran_yonu"]["taraf"]
    assert shots[1]["ekran_yonu"]["bakis"] == {"baba": "left"} and shots[2]["ekran_yonu"]["bakis"] == {"cocuk": "right"}
    cumle = sureklilik.yon_cumlesi(shots[1]["ekran_yonu"], {"baba": "the father", "cocuk": "the child"})
    assert cumle == "the father is framed right of center, looking toward frame left at the child"


def test_video_hazirla_yonu_prompta_ekler():
    c = {"schema_version": "1.0", "dizi_id": "d", "bolum_no": 1, "sahne_id": "S03",
         "shots": [_sh(1, [3], ["cocuk", "baba"], size="wide shot"), _sh(2, [4], ["baba"])]}
    v = shot_list.video_hazirla(c, None, SAHNE, {"baba": "the father", "cocuk": "the child"})
    assert "the child stays on the left side of the frame" in v["shots"][0]["video_prompt"]
    assert "looking toward frame left at the child" in v["shots"][1]["video_prompt"]


def test_juri2_sikisik_grubu_yuksek_sorun_sayar():
    import juri2

    rapor = {"shots": [{"shot": 1, "dosya": "g1.mp4", "bas_s": 0, "son_s": 2, "sikisik": True},
                       {"shot": 2, "dosya": "g1.mp4", "bas_s": 2, "son_s": 4, "sikisik": True},
                       {"shot": 3, "dosya": "g2.mp4", "bas_s": 4, "son_s": 6}]}
    o = {"eksik_plan": [], "ses": None, "toplam_s": 6}
    s = juri2.kural_sorunlari(o, [{"shot": n, "duration_s": 2} for n in (1, 2, 3)], rapor)
    assert len(s) == 1 and s[0]["shots"] == [1, 2] and s[0]["ciddiyet"] == "yuksek" and s[0]["asama"] == "video"
