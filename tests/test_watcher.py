"""Watcher durum makinesi: geçici proje klasöründe, LLM ve GPU yok."""
import json

import pytest

import watcher


@pytest.fixture
def w(tmp_path):
    (tmp_path / "proje.json").write_text(json.dumps({"dizi_id": "test", "butce_usd": 1.0}), encoding="utf-8")
    return watcher.Watcher(tmp_path)


def test_basarili_asama_bir_kez_calisir(w):
    sayac = []
    assert w.calistir("a", lambda: sayac.append(1) or {"ok": 1}) == {"ok": 1}
    assert w.calistir("a", lambda: sayac.append(1) or {"ok": 2}) == {"ok": 1}  # idempotent
    assert sayac == [1] and w.asama("a")["durum"] == "tamam"


def test_hata_yeniden_denenir_sonra_eskale(w):
    def bozuk():
        raise RuntimeError("bozuk")

    with pytest.raises(watcher.Eskalasyon):
        w.calistir("a", bozuk, yeniden_dene=1)
    assert w.asama("a")["durum"] == "insan_bekliyor" and w.asama("a")["deneme"] == 2
    assert "bozuk" in (w.proje / "eskalasyon.md").read_text(encoding="utf-8")
    with pytest.raises(watcher.Eskalasyon):  # insan çözene kadar çalışmaz
        w.calistir("a", lambda: 1)


def test_dis_bekliyor(w):
    def bekle():
        raise watcher.DisBekliyor("GPU yok")

    with pytest.raises(watcher.DisBekliyor):
        w.calistir("a", bekle)
    assert w.asama("a")["durum"] == "dis_bekliyor"


def test_butce_asimi_eskale(w):
    w.ayar["gpu_saat_usd"] = 3600.0  # saniyesi 1 $
    with pytest.raises(watcher.Eskalasyon):
        w.gpu_kaydi(2.0, "test")


def test_durum_dosyalari_yazilir(w):
    w.calistir("a", lambda: 1)
    durum = json.loads((w.proje / "durum.json").read_text(encoding="utf-8"))
    assert durum["asamalar"]["a"]["durum"] == "tamam"
    olaylar = [json.loads(s) for s in (w.proje / "olaylar.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [o["tur"] for o in olaylar] == ["basla", "bitti"]


def test_cli_yeni_onay_durum(tmp_path, capsys):
    kitap = tmp_path / "kitap.txt"
    kitap.write_text("metin", encoding="utf-8")
    p = tmp_path / "proje"
    assert watcher.main(["yeni", str(p), "--dizi-id", "t", "--kitap", str(kitap), "--eser", "E", "--yazar", "Y",
                         "--lisans", "Kamu malı"]) == 0
    assert watcher.main(["onay", str(p), "baslangic"]) == 0
    assert watcher.main(["durum", str(p)]) == 0
    assert "baslangic_onayi" in capsys.readouterr().out


def test_yarida_kalan_asama_yeniden_baslar(w):
    """Süreç ölünce aşama "calisiyor"da kalıyordu; elle `cozuldu` gerekiyordu (In His Shadows b01.video)."""
    w.ayarla("b01.video", "calisiyor")
    assert w.kilit_al()  # kilit bizde: "calisiyor" bir önceki süreçten kalmıştır
    assert w.yarida_kalanlari_sifirla() == ["b01.video"]
    assert w.asama("b01.video")["durum"] == "yeniden"
    w.kilit_birak()


def test_ikinci_watcher_baslamaz(w):
    import kilit

    assert w.kilit_al()
    assert not kilit.Kilit(w.proje / ".watcher.kilit").al()  # aynı süreçte ikinci tutucu da reddedilir
    assert kilit.Kilit.canli_mi(w.proje / ".watcher.kilit")
    w.kilit_birak()
    assert not kilit.Kilit.canli_mi(w.proje / ".watcher.kilit")


def test_durum_yanlis_yolda_proje_kurmaz(tmp_path, capsys):
    assert watcher.main(["durum", str(tmp_path / "yok")]) == 2
    assert not (tmp_path / "yok").exists()
    assert "proje.json yok" in capsys.readouterr().out


def test_klip_yeniden_uretimi_eski_klibi_kenara_alir_ve_asamalari_acar(w):
    """1./2. jüri klibi reddedince eskiden hiçbir şey olmuyordu: klip yerinde kalıyor, not prompt'a girmiyordu."""
    k = watcher.bolum_klasoru(w, 1)
    (k / "klipler").mkdir()
    (k / "klipler" / "shot_03.mp4").write_bytes(b"x")
    for ad in ("b01.video", "b01.juri1.shot03", "b01.kurgu"):
        w.ayarla(ad, "tamam")
    assert watcher.klipleri_yeniden_uret(w, 1, {3: "yüz tutarsız"}, "1. jüri") == [3]
    assert not (k / "klipler" / "shot_03.mp4").exists() and (k / "klipler" / "eski" / "shot_03_t1.mp4").exists()
    assert w.asama("b01.video")["durum"] == "yeniden" and w.asama("b01.juri1.shot03")["durum"] == "yeniden"
    assert w.asama("b01.kurgu")["durum"] == "yeniden"
    assert watcher.oku(k / "yeniden_uretim.json") == {"notlar": {"3": "yüz tutarsız"}, "tur": {"3": 1}}
    (k / "klipler" / "shot_03.mp4").write_bytes(b"y")  # ikinci tur
    watcher.klipleri_yeniden_uret(w, 1, {3: "hâlâ tutarsız"}, "2. jüri")
    assert (k / "klipler" / "eski" / "shot_03_t2.mp4").exists()
