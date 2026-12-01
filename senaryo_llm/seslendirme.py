"""Türkçe replik ve anlatıcı seslendirmesi (yerel, çevrimdışı, GPU'suz): Piper TTS.

LTX Türkçe modda repliğin metnini görmez (görüntüye yazı basmasın diye), yani klibin kendi "konuşması" uydurma
sestir. Bu modül kurgu raporundaki her replik/dış ses satırını gerçek kelimelerle seslendirir; `son_kurgu` bunu
klip sesinin üstüne basar ve konuşma sırasında klibin kendi konuşmasını kısar.

Kitap metni hiçbir dış servise gitmez. Piper yoksa ya da model bulunamazsa satırlar `eksik` olarak raporlanır;
bölüm yine de (seslendirmesiz) tamamlanır.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PAYI_BAS_S = 0.15          # replik, planın başladığı andan bu kadar sonra başlar
AZAMI_HIZLANDIRMA = 1.30   # sığmayan replik en çok bu kadar hızlandırılır
TASMA_S = 0.6              # hızlandırma da yetmezse bir sonraki plana en çok bu kadar taşar
KONUSMA_UZUNLUGU = 0.85  # Piper length_scale (<1 daha hızlı); dfki varsayılanı kısa planlara fazla yavaş
COCUK_YAS = 14
COCUK_PERDE = 1.28
SAMPLE = 22050


def model_klasoru() -> Path:
    return Path(os.environ.get("PIPER_MODELLERI") or r"F:\claude\modeller\piper")


def sure_s(yol: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(yol)],
                       capture_output=True, text=True)
    return float(r.stdout.strip() or 0)


def satirlari_cikar(rapor: dict, shots: list[dict], bible: dict) -> list[dict]:
    """Kurgu raporundaki plan zamanlarına göre seslendirilecek satırlar: replikler ve dış ses."""
    yas = {c["id"]: c.get("yas") for c in bible.get("characters", [])}
    ad = {c["id"]: c.get("name", c["id"]) for c in bible.get("characters", [])}
    zaman = {(r.get("scene"), r["shot"]): r for r in rapor["shots"]}
    cikis = []
    for s in shots:
        r = zaman.get((s.get("scene"), s["shot"]))
        if not r:
            continue
        d = s.get("dialogue") or {}
        no = f"{s.get('scene')}_{s['shot']:02d}"
        if (d.get("line") or "").strip():
            cikis.append({"id": f"tts_{no}_d", "tur": "replik", "konusan": d.get("speaker"), "ad": ad.get(d.get("speaker")),
                          "yas": yas.get(d.get("speaker")), "ton": d.get("ton", ""), "metin": d["line"].strip(),
                          "bas_s": r["bas_s"], "son_s": r["son_s"]})
        if (s.get("voiceover") or "").strip() and s["voiceover"].strip() != (d.get("line") or "").strip():
            cikis.append({"id": f"tts_{no}_a", "tur": "anlatici", "konusan": "anlatici", "ad": "Anlatıcı", "yas": None,
                          "ton": "", "metin": s["voiceover"].strip(), "bas_s": r["bas_s"], "son_s": r["son_s"]})
    return cikis


def ses_sec(satir: dict, sesler: dict) -> dict:
    """{'model': dosya adı (uzantısız), 'perde': 1.0}. sesler: proje.json 'tts_sesleri'
    (karakter_id | 'anlatici' | 'cocuk' | 'varsayilan' -> {'model','perde'}). Çocuk karakterler perdeyle inceltilir."""
    if satir.get("konusan") in sesler:
        return dict(sesler[satir["konusan"]])
    cocuk = (satir.get("yas") or 99) <= COCUK_YAS
    if cocuk and "cocuk" in sesler:
        return dict(sesler["cocuk"])
    v = dict(sesler.get("varsayilan") or {"model": "tr_TR-fahrettin-medium"})
    if cocuk:
        v["perde"] = float(v.get("perde", 1.0)) * COCUK_PERDE
    return v


def piper_python() -> str:
    """Piper ayrı bir venv'de kurulu olabilir (Windows: Python 3.13 venv); PIPER_PYTHON ya da proje.json tts_python."""
    return os.environ.get("PIPER_PYTHON") or sys.executable


def piper_calisir() -> bool:
    try:
        r = subprocess.run([piper_python(), "-c", "import piper"], capture_output=True)
    except OSError:
        return False
    return r.returncode == 0


def sentezle(metin: str, model: Path, cikti: Path) -> None:
    r = subprocess.run([piper_python(), "-m", "piper", "--model", str(model), "--output_file", str(cikti),
                        "--length_scale", str(KONUSMA_UZUNLUGU)],
                       input=metin, capture_output=True, text=True, encoding="utf-8")
    if r.returncode or not cikti.exists():
        raise RuntimeError(f"piper: {r.stderr.strip()[-300:]}")


def isle(ham: Path, cikti: Path, perde: float, hiz: float) -> None:
    """Perde (asetrate) + hız (atempo) + 48 kHz stereo."""
    zincir = []
    if abs(perde - 1) > 0.01:
        zincir.append(f"asetrate={int(SAMPLE * perde)},aresample={SAMPLE},atempo={1 / perde:.4f}")
    if hiz > 1.01:
        zincir.append(f"atempo={hiz:.4f}")
    zincir.append("aformat=sample_rates=48000:channel_layouts=stereo")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(ham), "-af", ",".join(zincir), str(cikti)],
                   check=True)


def uret(satirlar: list[dict], klasor: Path, sesler: dict | None = None, model_kok: Path | None = None) -> dict:
    """Her satır için klasor/<id>.wav üretir. Dönen sözlük `konusma` listesi (bas_s, son_s, dosya) ve `eksik`."""
    sesler = sesler or {}
    klasor.mkdir(parents=True, exist_ok=True)
    kok = model_kok or model_klasoru()
    sonuc, eksik, uyarilar = [], [], []
    if not satirlar:
        return {"konusma": [], "eksik": [], "uyarilar": []}
    if not piper_calisir():
        return {"konusma": [], "eksik": [s["id"] for s in satirlar],
                "uyarilar": ["piper-tts kurulu değil (pip install piper-tts): replikler seslendirilmedi"]}
    tmp = Path(tempfile.mkdtemp())
    bitis_planda: dict[float, float] = {}
    try:
        for s in satirlar:
            hedef = klasor / f"{s['id']}.wav"
            v = ses_sec(s, sesler)
            model = kok / f"{v['model']}.onnx"
            if not model.exists():
                eksik.append(s["id"])
                uyarilar.append(f"{s['id']}: ses modeli yok: {model}")
                continue
            ham = tmp / f"{s['id']}_ham.wav"
            try:
                sentezle(s["metin"], model, ham)
            except RuntimeError as e:
                eksik.append(s["id"])
                uyarilar.append(f"{s['id']}: {e}")
                continue
            perde = float(v.get("perde", 1.0))
            ham_sn = sure_s(ham) / perde if perde != 1 else sure_s(ham)
            sigan = max(0.5, s["son_s"] - s["bas_s"] - PAYI_BAS_S - 0.1)
            hiz = 1.0
            if ham_sn > sigan:
                hiz = min(AZAMI_HIZLANDIRMA, ham_sn / sigan)
            isle(ham, hedef, perde, hiz)
            sn = sure_s(hedef)
            if sn > sigan + TASMA_S:
                uyarilar.append(f"{s['id']}: {sn:.1f} sn, plana {sigan:.1f} sn sığıyor (shot list'te süre kısa)")
            bas = max(s["bas_s"] + PAYI_BAS_S, bitis_planda.get(s["bas_s"], 0) + 0.2)  # aynı plandaki satırlar sırayla
            bitis_planda[s["bas_s"]] = bas + sn
            sonuc.append({"id": s["id"], "tur": s["tur"], "konusan": s["konusan"], "dosya": hedef.name,
                          "bas_s": round(bas, 3), "son_s": round(bas + sn, 3), "hiz": round(hiz, 2), "metin": s["metin"]})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"konusma": sonuc, "eksik": eksik, "uyarilar": uyarilar}


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Türkçe replik/anlatıcı seslendirmesi (Piper, yerel)")
    ap.add_argument("--rapor", type=Path, required=True, help="<video>_kurgu.json")
    ap.add_argument("--shots", type=Path, required=True, help="bolum_shots.json")
    ap.add_argument("--bible", type=Path, required=True)
    ap.add_argument("--cikti", type=Path, required=True)
    a = ap.parse_args(argv)
    oku = lambda p: json.loads(p.read_text(encoding="utf-8"))  # noqa: E731
    shots = oku(a.shots)
    sonuc = uret(satirlari_cikar(oku(a.rapor), shots["shots"] if isinstance(shots, dict) else shots, oku(a.bible)), a.cikti)
    (a.cikti / "tts_plani.json").write_text(json.dumps(sonuc, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(sonuc['konusma'])} satır seslendirildi, {len(sonuc['eksik'])} eksik")
    for u in sonuc["uyarilar"]:
        print("   UYARI", u)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
