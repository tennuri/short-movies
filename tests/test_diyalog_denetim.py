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
