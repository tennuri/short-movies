# script2shot

Senaryo sahnesinden ayrıntılı shot list üreten v5 modelinin (Qwen3-8B QLoRA) çıkarım araçları. Kitap zinciri
`proje.json`'da `"script2shot": true` iken `bNN.s2s` aşamasında bunları kullanır (`senaryo_llm/script2shot_kopru.py`).

| Dosya | İş |
| --- | --- |
| `cikar_v3.py` | Fountain sahneleri → beat'lere bölünmüş shot list (GPU, `unsloth`) |
| `kurallar.py` | model çıktısına kural düzeltmeleri: çekim sayısı hedefi, gece/gündüz ışığı, INSERT/CLOSE ON/POV/WIDE talimatları, kadrajdaki kişiler |
| `v3_bicim.py` | istem ve satır biçimi (numaralı senaryo satırları) |
| `yukleme_sunucu.py` | pod'a dosya yükleme/indirme için küçük token korumalı HTTP sunucusu |
| `pod_cikarim.sh` | pod'da kurulum + çıkarım + kendini durdurma |

Repoda olmayanlar: eğitim ve veri hazırlama betikleri, eğitim verisi (script2shot CC BY-NC, MovieNet yalnızca
araştırma) ve LoRA ağırlıkları. Model bu yüzden ticari olmayan kullanım içindir.

## Çıkarım

```sh
# pod'da (fiyatı önceden kontrol edin; iş bitince pod durdurulur)
SCRIPT2SHOT_LORA=/workspace/egitim_v5/run/lora nohup sh pod_cikarim.sh s2s_girdi.jsonl s2s_cikti.jsonl &
```

Girdi her satırda `{"ad": "S01", "fountain": "..."}`. `--lora` verilmezse sırayla `SCRIPT2SHOT_LORA`,
`script2shot/model/v5/lora`, `/workspace/egitim_v5/run/lora` denenir. Örnekleme 0,9 / 0,95 / top-k kapalı;
çekim sayısını hep verin (`oto` = kelime/12, 4–30), serbest modda model 1–3 çekim yazıyor.

`kurallar.py` ve `v3_bicim.py` GPU istemez; testleri `tests/test_script2shot.py`.
