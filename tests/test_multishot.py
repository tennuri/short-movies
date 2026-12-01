import multishot


def _sh(n, sure, scene="S01", **kw):
    d = {"shot": n, "scene": scene, "characters": ["k1"], "size": "medium shot", "angle": "eye level",
         "movement": "static", "action": f"The boy does thing {n}.", "lighting": "soft daylight", "audio": "straw rustling",
         "dialogue": None, "duration_s": sure, "lip_sync": False}
    d.update(kw)
    return d


BIBLE = {"characters": [{"id": "k1", "name": "Ali", "visual": "A nine-year-old boy with short dark hair, wearing a vest and boots, knees dusty."}]}


def test_gruplama_sure_ve_sahne():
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
