"""TRIBE v2 (Meta FAIR) ile bölüm videosundan tahmini beyin tepkisi eğrisi çıkarır. GPU pod'unda çalışır.

Kurulum (pod'da, bir kez):
    git clone https://github.com/facebookresearch/tribev2 && cd tribev2 && pip install -e .
    huggingface-cli login     # metin kodlayıcı gated LLaMA 3.2-3B'yi kullanıyor
Çalıştırma:
    python tribe_calistir.py bolum1.mp4 --cikti bolum1_tribe.json

Çıktı (juri2.py --tribe ile okunur):
    {"model": "facebook/tribev2", "tr_s": ..., "zaman_s": [...], "aktivasyon_z": [...], "vertex": 20484, ...}
aktivasyon_z: her zaman adımında korteks genelindeki ortalama |tahmin|, bölüm içinde z-puanı.
Bu bir "ilgi" ölçüsü değil, tahmini nöral tepki gücünün vekilidir; düşük bölgeler dikkat düşüşü adayıdır.

LİSANS: TRIBE v2 CC BY-NC 4.0 (ticari olmayan). Ticari bir yayın hattında kullanmadan önce lisansı kontrol et.
Zaman çözünürlüğü (TR) model kartında yazmıyor; segments'ten okunamazsa video süresi / adım sayısı kullanılır.
README'ye göre tahminler hemodinamik gecikme için 5 sn geriye kaydırılmış durumda.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def video_suresi(yol: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(yol)],
                       capture_output=True, text=True, check=True)
    return float(r.stdout.strip())


def _segment_zamanlari(segments, n: int) -> list[float] | None:
    """segments nesnesinden başlangıç zamanlarını okumaya çalışır (biçimi belgelenmemiş)."""
    try:
        import pandas as pd  # noqa: F401
        if hasattr(segments, "columns"):
            for ad in ("start", "onset", "time", "t"):
                if ad in segments.columns and len(segments) == n:
                    return [float(x) for x in segments[ad]]
        if isinstance(segments, (list, tuple)) and len(segments) == n:
            for ad in ("start", "onset"):
                if all(hasattr(s, ad) for s in segments):
                    return [float(getattr(s, ad)) for s in segments]
    except Exception:
        pass
    return None


def calistir(video: Path, onbellek: Path) -> dict:
    import numpy as np
    from tribev2 import TribeModel

    model = TribeModel.from_pretrained("facebook/tribev2", cache_folder=str(onbellek))
    olaylar = model.get_events_dataframe(video_path=str(video))
    tahmin, segments = model.predict(events=olaylar)
    tahmin = np.asarray(tahmin)  # (n_zaman, n_vertex)
    n = tahmin.shape[0]
    sure = video_suresi(video)
    zaman = _segment_zamanlari(segments, n)
    tr = (zaman[1] - zaman[0]) if zaman and n > 1 else sure / n
    zaman = zaman or [round(i * tr, 3) for i in range(n)]
    guc = np.abs(tahmin).mean(axis=1)
    z = (guc - guc.mean()) / (guc.std() + 1e-8)
    return {"model": "facebook/tribev2", "video": video.name, "video_sure_s": round(sure, 3), "tr_s": round(tr, 3),
            "tr_kaynagi": "segments" if _segment_zamanlari(segments, n) else "sure/adim", "vertex": int(tahmin.shape[1]),
            "zaman_s": [round(float(t), 3) for t in zaman], "aktivasyon_z": [round(float(x), 4) for x in z]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("video", type=Path)
    ap.add_argument("--cikti", type=Path, required=True)
    ap.add_argument("--onbellek", type=Path, default=Path("./tribe_cache"))
    a = ap.parse_args(argv)
    sonuc = calistir(a.video, a.onbellek)
    a.cikti.write_text(json.dumps(sonuc, ensure_ascii=False), encoding="utf-8")
    print(f"{a.cikti}: {len(sonuc['zaman_s'])} adım, TR {sonuc['tr_s']} sn ({sonuc['tr_kaynagi']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
