import subprocess

import seslendirme
import son_kurgu


def test_satirlar_replik_ve_anlatici():
    rapor = {"shots": [{"shot": 1, "scene": "S01", "bas_s": 0, "son_s": 4}, {"shot": 2, "scene": "S01", "bas_s": 4, "son_s": 7}]}
    shots = [{"shot": 1, "scene": "S01", "dialogue": {"speaker": "k1", "line": "Merhaba.", "ton": "sakin"}, "voiceover": ""},
             {"shot": 2, "scene": "S01", "dialogue": None, "voiceover": "Annem gideli üç ay olmuştu."}]
    bible = {"characters": [{"id": "k1", "name": "Ali", "yas": 8}]}
    s = seslendirme.satirlari_cikar(rapor, shots, bible)
    assert [x["tur"] for x in s] == ["replik", "anlatici"]
    assert s[0]["bas_s"] == 0 and s[1]["bas_s"] == 4


def test_ses_secimi_cocuk_perdesi():
    cocuk = {"konusan": "k1", "yas": 8}
    assert seslendirme.ses_sec(cocuk, {})["perde"] > 1
    assert seslendirme.ses_sec({"konusan": "k2", "yas": 40}, {"k2": {"model": "m", "perde": 0.9}})["model"] == "m"
    assert seslendirme.ses_sec({"konusan": "anlatici", "yas": None}, {"varsayilan": {"model": "v"}})["model"] == "v"


def test_piper_yoksa_eksik_raporlanir(tmp_path, monkeypatch):
    monkeypatch.setattr(seslendirme, "piper_calisir", lambda: False)
    s = [{"id": "tts_a", "tur": "replik", "konusan": "k", "yas": 30, "metin": "x", "bas_s": 0, "son_s": 2}]
    r = seslendirme.uret(s, tmp_path)
    assert r["eksik"] == ["tts_a"] and r["konusma"] == []


def test_ses_filtresi_konusma_ve_kisma(tmp_path):
    (tmp_path / "a.wav").write_bytes(b"x")
    girisler, af, uyari = son_kurgu.ses_filtresi(None, tmp_path, 1, [{"id": "a", "dosya": "a.wav", "bas_s": 1.0, "son_s": 2.5}])
    assert len(girisler) == 1 and "between(t,0.950,2.550)" in af and "[vbus]" in af and not uyari
    _, af2, u2 = son_kurgu.ses_filtresi(None, tmp_path, 1, [{"id": "b", "dosya": "yok.wav", "bas_s": 0, "son_s": 1}])
    assert u2 and "[vbus]" not in af2


def test_ses_filtresi_ffmpeg_calisir(tmp_path):
    ff = lambda *a: subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *a], check=True)  # noqa: E731
    ff("-f", "lavfi", "-i", "color=c=black:s=64x64:d=4:r=24", "-f", "lavfi", "-i", "sine=f=300:d=4", "-shortest", str(tmp_path / "v.mp4"))
    ff("-f", "lavfi", "-i", "sine=f=800:d=1", str(tmp_path / "k.wav"))
    g, af, _ = son_kurgu.ses_filtresi(None, tmp_path, 1, [{"id": "k", "dosya": "k.wav", "bas_s": 1.0, "son_s": 2.0}])
    komut = [str(tmp_path / "v.mp4")]
    ff("-i", komut[0], *sum((["-i", x] for x in g), []), "-filter_complex", af, "-map", "0:v", "-map", "[aout]", str(tmp_path / "o.mp4"))
    assert (tmp_path / "o.mp4").stat().st_size > 0
