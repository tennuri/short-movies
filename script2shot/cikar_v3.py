"""v3 LoRA ile çıkarım: Fountain -> numaralı satırlar -> beat'lere bölünmüş shot list.

Kural katmanı: sahne saatiyle çelişen ışık düzeltilir; INSERT/CLOSE ON/POV/WIDE talimatı
listede karşılıksızsa, talimatın geçtiği satırı kapsayan beat'e zorunlu çekim eklenir.
Kullanım: python cikar_v3.py --girdi deneme.jsonl --cikti deneme_v3.jsonl
          [--lora yol] [--tekrar 3] [--cekim-sayisi oto|serbest|N]
Varsayılan model v5 (27 Kasım 2026, v5/v6 karşılaştırması: cikti/deneme/ltx_karsi). --lora verilmezse
sırayla SCRIPT2SHOT_LORA ortam değişkeni, <proje>/model/v5/lora, /workspace/egitim_v5/run/lora denenir.
"""
import argparse
import json
import os
import re
from pathlib import Path

from unsloth import FastLanguageModel

import kurallar
import v3_bicim as B

VARSAYILAN_ADAYLAR = [os.environ.get("SCRIPT2SHOT_LORA"),
                      str(Path(__file__).resolve().parent.parent / "model" / "v5" / "lora"),
                      "/workspace/egitim_v5/run/lora"]


def varsayilan_lora():
    for yol in VARSAYILAN_ADAYLAR:
        if yol and os.path.isdir(yol):
            return yol
    raise SystemExit("v5 LoRA bulunamadı; --lora verin. Denenenler: " + ", ".join(filter(None, VARSAYILAN_ADAYLAR)))


ap = argparse.ArgumentParser()
ap.add_argument("--lora", default=None, help="boşsa varsayılan model v5")
ap.add_argument("--girdi", required=True)
ap.add_argument("--cikti", required=True)
ap.add_argument("--tekrar", type=int, default=3)
ap.add_argument("--cekim-sayisi", default="oto")
a = ap.parse_args()


def kural_uygula(j, satirlar, fountain):
    rapor = {"isik": 0, "eklenen": []}
    tum = [s for b in j["beats"] for s in b["shots"]]
    rapor["isik"] = kurallar.isik_duzelt(tum, fountain)
    for desen, sablon, karsilik in kurallar.TALIMATLAR:
        satir = next((i for i, s in enumerate(satirlar, 1) if re.search(desen, s)), None)
        if satir is None or any(karsilik(s) for s in tum):
            continue
        beat = next((b for b in j["beats"] if b["lines"][0] <= satir <= b["lines"][1]), j["beats"][-1])
        komsu = beat["shots"][0] if beat["shots"] else {}
        yeni = dict(sablon, composition="Center",
                    kaynak=f"senaryo satır {satir}: {satirlar[satir - 1][:60]}")
        for k in ("lighting_type", "lighting_condition"):
            if k in komsu:
                yeni[k] = komsu[k]
        beat["shots"].append(yeni)
        tum.append(yeni)
        rapor["eklenen"].append(yeni["kaynak"])
    rapor["kisi"] = kurallar.kisi_duzelt(j, satirlar, BILINEN)
    no = 0
    for b in j["beats"]:
        for i, s in enumerate(b["shots"]):
            no += 1
            b["shots"][i] = {"shot": no, **{k: v for k, v in s.items() if k != "shot"}}
    j["shot_count"] = no
    return j, rapor


# girdi dosyası tek bir hikâyenin sahneleriyse karakterler sahneler arasında tanınsın
BILINEN = kurallar.karakterler([x for l in open(a.girdi, encoding="utf-8")
                                for x in B.fountain_satirlari(json.loads(l)["fountain"])])
lora = a.lora or varsayilan_lora()
print("model:", lora, flush=True)
model, tok = FastLanguageModel.from_pretrained(lora, max_seq_length=4608, load_in_4bit=True)
FastLanguageModel.for_inference(model)
with open(a.cikti, "w", encoding="utf-8") as f:
    for l in open(a.girdi, encoding="utf-8"):
        s = json.loads(l)
        satirlar = B.fountain_satirlari(s["fountain"])
        hedef = None
        if a.cekim_sayisi == "oto":
            hedef = kurallar.hedef_cekim_sayisi(s["fountain"])
        elif a.cekim_sayisi != "serbest":
            hedef = int(a.cekim_sayisi)
        istem = tok.apply_chat_template([{"role": "user", "content": B.istem_yaz(satirlar, hedef)}],
                                        tokenize=False, add_generation_prompt=True, enable_thinking=False)
        ids = tok(istem, return_tensors="pt", add_special_tokens=False).to("cuda")
        for k in range(a.tekrar):
            out = model.generate(**ids, max_new_tokens=3072, do_sample=True, temperature=0.9,
                                 top_p=0.95, top_k=0)  # deneme 8: 0.7/0.8/20 plan dağılımını çökertiyordu
            t = tok.decode(out[0, ids["input_ids"].shape[1]:], skip_special_tokens=True)
            try:
                j = json.loads(t)
                model_sayi = sum(len(b["shots"]) for b in j["beats"])
                j, rapor = kural_uygula(j, satirlar, s["fountain"])
            except Exception:
                j, rapor, model_sayi = None, None, None
            f.write(json.dumps({"ad": s["ad"], "deneme": k + 1, "satirlar": satirlar, "hedef": hedef,
                                "model_cekim": model_sayi, "kural": rapor, "gecerli": j is not None,
                                "shot_list": j, "ham": t}, ensure_ascii=False) + "\n")
            f.flush()
            print(s["ad"], k + 1, "geçerli" if j else "GEÇERSİZ", "hedef", hedef, "model", model_sayi,
                  "beat", len(j["beats"]) if j else "", rapor, flush=True)
print("HEPSI_TAMAM", flush=True)
