# short-movies

Kitaptan kısa diziye yapay zekâ üretim hattının parçaları. Zinciri `senaryo_llm/watcher.py` yürütür:
kitap → bible → bölüm planı → screenplay → tür → (script2shot) → shot list → previz → kare → video →
1. jüri → kurgu → müzik/SFX → son kurgu → 2. jüri → insan onayı.

## Kurulum

Yerel bilgisayar (Python 3.10+):

```sh
pip install -r requirements.txt          # jsonschema, openai
```

LLM anahtarları yalnızca ortam değişkeninden okunur: `DEEPSEEK_API_KEY` (varsayılan), `MOONSHOT_API_KEY` (Kimi).
Bütün LLM çağrıları (1. jüri dahil) `llm.py` üzerinden gider; sağlayıcı `proje.json` "saglayici" alanından seçilir.

Python dışı araçlar:

| Araç | Nerede | Hangi aşama |
| --- | --- | --- |
| `ffmpeg`, `ffprobe` | yerel, PATH'te | kurgu, son kurgu, 1. ve 2. jüri kareleri, ses ölçümü |
| Blender 4.x | yerel, CPU yeterli | previz |
| ComfyUI | GPU pod'u, adresi `COMFY_URL` | kare, video, müzik/SFX |
| script2shot v5 | GPU pod'u, çıkarım araçları `script2shot/` (LoRA ağırlıkları repoda değil) | `bNN.s2s` (varsayılan açık, `"script2shot": false` ile kapanır) |
| TRIBE v2 | GPU pod'u, `tribe_calistir.py` (numpy, pandas, tribev2) | 2. jüri, isteğe bağlı |

Araç yolları makineye göre `senaryo_llm/yollar.py` bulur: önce ortam değişkeni, sonra PATH, sonra bilinen yerler
(Windows, Linux, macOS). Gerekirse ayarla: `BLENDER_YOLU`, `BALONCUK_FONTU` (.ttf), `TARAYICI_YOLU` (storyboard PNG'si
için Chrome/Edge), `COMFY_MODEL_KOK` (pod'da ComfyUI models klasörü).

ComfyUI'de gereken modeller (`ComfyUI/models/` altında):

| Aşama | Dosya |
| --- | --- |
| Video ve LTX tek kare (`workflows/ltx_ref_api.json`) | `ltx-2.5-22b-distilled-transformer-comfy-int8-convrot`, `ltx-2.5-video-vae-bf16`, `ltx-2.5-audio-vae-bf16`, `ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0`, `gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot`, `gemma4_e2b_it_int8_convrot` |
| Qwen kare (`proje.json` `"kare_modeli": "qwen"`) | `qwen_image_2512_fp8_e4m3fn`, `qwen_2.5_vl_7b_fp8_scaled`, `qwen_image_vae` |
| Müzik / SFX (`ses_uret.py`, indirme komutu `kurulum_komutu()`) | `ace_step_v1_3.5b`, `stable-audio-open-1.0`, `t5-base` |

LTX şablonu ComfyUI'nin yerleşik LTXV düğümlerini kullanır (`LTXVImgToVideoInplace`, `LTXVConcatAVLatent`,
`LTXVLatentUpsampler`, `TextGenerateLTX2Prompt` vb.); ses için `EmptyAceStepLatentAudio`, `TextEncodeAceStepAudio`.

## Kullanım

```sh
cd senaryo_llm
python watcher.py yeni diziler/kasagi --dizi-id kasagi --kitap kitaplar/kasagi.txt --eser "Kaşağı" \
    --yazar "Ömer Seyfettin" --lisans "Kamu malı" --bolum-sayisi 3
python watcher.py onay diziler/kasagi baslangic --not "lisans kontrol edildi"   # insan
python watcher.py calistir diziler/kasagi --bolum 1
python watcher.py durum diziler/kasagi
python watcher.py ayarlar diziler/kasagi   # proje.json ayarları, kaynakları ve etkiledikleri modül
python watcher.py cozuldu diziler/kasagi b01.juri2     # insana devredilen aşamayı sıfırla
```

Proje ayarlarının tam listesi, varsayılanları ve açıklamaları `senaryo_llm/ayarlar.py`'de; proje.json'da
bilinmeyen (yanlış yazılmış) bir anahtar olursa `calistir` uyarır.

Çıkış kodları: 0 bitti, 2 proje klasörü değil, 3 başlangıç onayı yok, 4 insana devredildi (`eskalasyon.md`), 5 dış kaynak bekleniyor
(GPU pod'u, script2shot çıktısı), 6 aynı projede başka bir watcher çalışıyor.
Süreç yarıda ölürse (bilgisayar kapandı) "calisiyor" kalan aşama bir sonraki `calistir`'da kendiliğinden yeniden başlar.

## Testler

LLM ya da GPU çağırmadan doğrulayıcıları, jüri kararlarını ve watcher durum makinesini dener.
Pod açmadan önce çalıştırın; GitHub'da her push'ta da çalışır.

```sh
pip install -r requirements-dev.txt
ruff check senaryo_llm script2shot tests     # tanımsız ad, kullanılmayan import
pytest -q
```

## Çalışma düzeni

Zincir doğrudan bu repo klonunun `senaryo_llm/` klasöründen çalışır; ayrı bir kopya tutulmaz.

- Kitap metinleri `senaryo_llm/kitaplar/`, bölüm çıktıları `senaryo_llm/diziler/` altında durur ve `.gitignore`
  sayesinde repoya girmez (telifli kitaplar, GB'larca çıktı).
- Kod değişikliği `.yedek_*` dosyasıyla değil dalla yapılır: `git switch -c <konu>`, değiştir, `pytest -q`, commit,
  PR. Eski hal `git log -p <dosya>` ya da `git restore --source <commit> <dosya>` ile geri gelir.
- Pod açmadan önce `ruff check senaryo_llm script2shot tests && pytest -q`: zincirin GPU'dan önceki hataları yerelde çıkar.

## Dosyalar

| Aşama | Dosyalar |
|---|---|
| Watcher | `watcher.py`, `llm.py` |
| Kitap → bible | `kitap_bible.py`, `bible.schema.json`, `bible_prompt.md`, `kitap_ozet_prompt.md`, `bolum_bol.py`, `lora_blueprint.py` |
| Senaryo LLM (bölüm planı) | `senaryo_llm.py`, `bolum_plani.schema.json`, `dogrula.py`, `senaryo_sistem_prompt.md` |
| Screenplay LLM (sahne sahne) | `sahne_senaryosu.schema.json`, `dogrula_sahne.py`, `screenplay_sistem_prompt.md`, `screenplay_kullanici_sablonu.md`, `prompt_olustur.py` |
| Tür modülü | `tur_saptama.schema.json`, `tur_profilleri.json`, `tur_sistem_prompt.md`, `tur_sapta.py` |
| script2shot köprüsü | `script2shot_kopru.py`; model çıkarımı `../script2shot/` (`cikar_v3.py`, `kurallar.py`, `pod_cikarim.sh`) |
| Shot list + storyboard | `shot_list.schema.json`, `shot_sistem_prompt.md`, `shot_list.py`, `storyboard.py` |
| Previz | `previz.py`, `previz_blender.py`, `previz_blocking.schema.json`, `previz_*_prompt.md` |
| Kare + video | `kare_uret.py`, `video_uret.py`, `workflows/ltx_ref_api.json`, `ltx_skill/` |
| 1. jüri (klip tutarlılığı) | `juri1.py`, `juri1_cevap.schema.json`, `juri1_sistem_prompt.md` |
| Kurgu, ses, son kurgu | `kurgu.py`, `kurgu_duzelt.py`, `muzik_yonetmeni.py`, `ses_uret.py`, `son_kurgu.py` |
| 2. jüri | `juri2.py`, `juri2_prompt.md`, `tribe_calistir.py` |

`cikti_*`, `kimi_*`, `shots_S02.json`, `tur_ayarlari.json`, `bolum1_shots.json`, `storyboard_S02.*`, `bible_kasagi*`
ve `plan_kasagi_b1.json` örnek çıktılardır; testler bunları kullanır. Kitap metinleri ve `diziler/` bölüm
çıktıları repoya konmaz.

## gorseller/

Üretim hattı şeması ve durum haritası (iPhone 14 Pro duvar kağıdı, 1179×2556).
