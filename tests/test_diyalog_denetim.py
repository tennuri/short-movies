import diyalog_denetim

BIBLE = {"characters": [{"id": "a", "name": "Ali", "visual": "a boy"}, {"id": "b", "name": "Veli", "visual": "a man"}]}


def _sh(no, konusan, kadrajda):
    return {"shot": no, "scene": "S01", "duration_s": 3, "size": "medium shot", "angle": "eye-level", "movement": "static",
            "action": "talks", "characters": kadrajda, "kaynak_satirlar": [1], "lip_sync": True,
            "dialogue": {"speaker": konusan, "line": "Merhaba"}}


SAHNE = {"S01": {"satirlar": [{"satir_no": 1, "tip": "diyalog", "karakter_id": "a", "replik": "Merhaba"}]}}


def test_dogru_atif_bulgu_yok():
    assert diyalog_denetim.denetle({"shots": [_sh(1, "a", ["a"])]}, SAHNE, BIBLE) == []


def test_yanlis_konusan_ve_kadraj_disi():
    b = diyalog_denetim.denetle({"shots": [_sh(1, "b", ["b"])]}, SAHNE, BIBLE)
    assert any("söyleniyor" in x for x in b) and any("kadrajında yok" in x for x in b)


def test_atlanan_replik():
    assert any("hiçbir planda yok" in x for x in diyalog_denetim.denetle({"shots": []}, SAHNE, BIBLE))


def test_duzelt_konusan_kadraj_lipsync():
    import copy

    sahne = {"S01": {"satirlar": [{"satir_no": 1, "tip": "diyalog", "karakter_id": "a", "replik": "Merhaba"}]}}
    bolum = {"shots": [dict(_sh(1, "b", ["b"]), lip_sync=False)]}
    y = diyalog_denetim.duzelt(bolum, copy.deepcopy(sahne), {})
    sh = bolum["shots"][0]
    assert sh["dialogue"]["speaker"] == "a" and "a" in sh["characters"] and sh["lip_sync"] is True and len(y) == 3
    assert diyalog_denetim.denetle(bolum, sahne, BIBLE) == []


def test_konusan_atamasi_degisir():
    sahne = {"S01": {"satirlar": [{"satir_no": 1, "tip": "diyalog", "karakter_id": "b", "replik": "Merhaba"}]}}
    diyalog_denetim.duzelt({"shots": []}, sahne, {("S01", 1): "a"})
    assert sahne["S01"]["satirlar"][0]["karakter_id"] == "a"
