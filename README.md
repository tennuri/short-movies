# short-movies

Kitaptan kısa diziye yapay zekâ üretim hattının parçaları.

## senaryo_llm/

| Aşama | Dosyalar |
|---|---|
| Senaryo LLM (bölüm planı) | `bolum_plani.schema.json`, `dogrula.py`, `ornek_bolum_plani.json` |
| Screenplay LLM (sahne sahne) | `sahne_senaryosu.schema.json`, `dogrula_sahne.py`, `screenplay_sistem_prompt.md`, `screenplay_kullanici_sablonu.md`, `prompt_olustur.py`, `ornek_ses_profilleri.json` |
| Tür modülü | `tur_saptama.schema.json`, `tur_profilleri.json`, `tur_sistem_prompt.md`, `tur_sapta.py` |
| Shot list + storyboard | `shot_list.schema.json`, `shot_sistem_prompt.md`, `shot_list.py`, `storyboard.py` |
| 1. jüri (klip tutarlılığı) | `juri1_cevap.schema.json`, `juri1_sistem_prompt.md`, `juri1.py` |

`cikti_*`, `shots_S02.json`, `tur_ayarlari.json`, `bolum1_shots.json` ve `storyboard_S02.*` örnek "Sisli Liman" bölümü üzerindeki deneme çıktılarıdır. LLM çağrıları henüz gerçek bir modelle test edilmedi.

Bible geri yazımı: bölüm planlarının `bible_degisiklikleri` alanı `bible_guncelle.py` ile onay bekleyen öneriye çevrilir; `python watcher.py onay <proje> bible --bolum N` bible.json'a yazar (`--reddet` kapatır).

Testler: `cd senaryo_llm && python -m pytest tests -q` (LLM çağrısı yapmaz).

Gereken: Python 3.10+, `pip install jsonschema anthropic`, kare çıkarma için `ffmpeg`.

## gorseller/

Üretim hattı şeması ve durum haritası (iPhone 14 Pro duvar kağıdı, 1179×2556).
