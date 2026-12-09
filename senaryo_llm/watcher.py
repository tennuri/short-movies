"""Genel watcher: boru hattını aşama aşama çalıştırır, durumu, günlüğü, bütçeyi, kadroyu ve türü izler,
çözemediği durumu insana devreder (eskalasyon).

Proje klasörü:
    <proje>/proje.json        ayarlar (dizi, kitap, bütçe, fiyatlar)
    <proje>/durum.json        her aşamanın durumu (bekliyor/tamam/hata/dis_bekliyor/insan_bekliyor/atlandi)
    <proje>/olaylar.jsonl     her olay bir satır (aşama başı/sonu, LLM çağrısı, maliyet, eskalasyon)
    <proje>/kadro.json        karakter kaydı: ilk görünüm (isim baloncuğu için), LoRA ve ses durumu
    <proje>/eskalasyon.md     insanın bakması gerekenler
    <proje>/bible.json, <proje>/b01/...   aşama çıktıları

İsteğe bağlı: proje.json'da "script2shot": true ise shot list LLM'inden önce b<NN>.s2s aşaması çalışır;
eğitilmiş script2shot v5 modelinin kamera önerisi (GPU pod'unda, dışarıda) shot list istemine eklenir
(script2shot_kopru.py). Aşama v5 çıktısı gelene kadar dis_bekliyor'da kalır; "cozuldu --atla" ile atlanır.

Başta ve sonda insan var: "baslangic" onayı (kitap + lisans) olmadan hiçbir şey çalışmaz; bölüm
"son" onayı (yayın) insanındır. Aşamalar idempotent: çıktısı olan "tamam" aşama yeniden çalışmaz.

    python watcher.py yeni diziler/kasagi --dizi-id kasagi --kitap kitaplar/kasagi.txt --eser "Kaşağı" \
        --yazar "Ömer Seyfettin" --lisans "Kamu malı" --bolum-sayisi 3 --butce-usd 20
    python watcher.py onay diziler/kasagi baslangic --not "lisans kontrol edildi"
    python watcher.py calistir diziler/kasagi --bolum 1 --animatik --previz S01
    python watcher.py durum diziler/kasagi
    python watcher.py cozuldu diziler/kasagi b01.juri2
    python watcher.py onay diziler/kasagi son --bolum 1
    python watcher.py onay diziler/kasagi bible --bolum 2 [--reddet]

Bible geri yazımı: bölüm planındaki bible_degisiklikleri (yeni karakter/mekân, ölüm, ...) b<NN>.bible_guncelleme
aşamasında öneriye çevrilir (b<NN>/bible_oneri.json + .md, yeni kayıtların taslağı LLM'den) ve insan onayına
sunulur (eskalasyon.md). Onaylanınca bible.json'a yazılır (önceki hâli bible.json.yedek_b<NN>). Bölüm yalnızca
öneri, o bölümde kullanılan ama bible'da olmayan bir kayıt eklerse bekler; sonraki bölümün planı ise önceki
bölümlerin önerileri onaylanmadan/reddedilmeden yazılmaz. proje.json "bible_otomatik_onay": true ise doğrulamadan
geçen öneri beklemeden uygulanır.
"""
from __future__ import annotations

import re

import argparse
import json
import os
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

KLASOR = Path(__file__).parent
DURUMLAR = ("bekliyor", "calisiyor", "tamam", "hata", "dis_bekliyor", "insan_bekliyor", "atlandi", "yeniden")
VARSAYILAN_AYAR = {
    "format": "short",
    "saglayici": "deepseek",
    "butce_usd": None,          # None: sınırsız (yalnızca kayıt)
    "azami_token": None,        # bütçe fiyat bilinmeden de sınırlanabilsin
    # 1M token başına USD; bilinmiyorsa null bırak (token yine sayılır, maliyet hesaplanmaz)
    "llm_fiyat": {"kimi": {"girdi": None, "cikti": None}, "deepseek": {"girdi": 0.3, "cikti": 1.2}},  # deepseek-flash yoğun saat fiyatı (üst sınır)
    "gpu_saat_usd": 0.59,       # RunPod A40 secure (2026-11 gözlemi)
    "juri2_azami_ret": 2,
    "previz": True,             # 2026-11-29 kullanıcı: her bölümde Blender previz sürekli açık (tüm sahneler)
}


def simdi() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def oku(y: Path, varsayilan=None):
    return json.loads(y.read_text(encoding="utf-8")) if y.exists() else varsayilan


def yaz(y: Path, veri) -> None:
    y.parent.mkdir(parents=True, exist_ok=True)
    tmp = y.with_suffix(y.suffix + ".tmp")
    tmp.write_text(json.dumps(veri, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, y)  # yarıda kesilirse eski dosya bozulmasın


class Eskalasyon(Exception):
    """Aşama insana devredildi; boru hattı bu bölümde durur."""


class DisBekliyor(Exception):
    """Aşama dış bir kaynağı (GPU pod'u, insan üretimi klip) bekliyor."""


# ================================================================ Watcher

class Watcher:
    def __init__(self, proje: Path):
        self.proje = proje
        self.ayar = {**VARSAYILAN_AYAR, **oku(proje / "proje.json", {})}
        self._icerik_kurallarini_uygula()
        self.durum = oku(proje / "durum.json", {"asamalar": {}, "maliyet": {"llm_usd": 0.0, "gpu_usd": 0.0,
                                                                            "girdi_token": 0, "cikti_token": 0,
                                                                            "llm_cagri": 0, "gpu_sn": 0.0}})
        self.kadro = oku(proje / "kadro.json", {})
        self._etkin = None

    # ---------------------------------------------------------------- kayıt
    def kaydet(self) -> None:
        yaz(self.proje / "durum.json", self.durum)
        yaz(self.proje / "kadro.json", self.kadro)

    def olay(self, tur: str, **veri) -> None:
        satir = {"zaman": simdi(), "tur": tur, "asama": self._etkin, **veri}
        with open(self.proje / "olaylar.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(satir, ensure_ascii=False) + "\n")

    def asama(self, ad: str) -> dict:
        return self.durum["asamalar"].setdefault(ad, {"durum": "bekliyor", "deneme": 0})

    def ayarla(self, ad: str, durum: str, **ek) -> None:
        assert durum in DURUMLAR, durum
        a = self.asama(ad)
        a.update(durum=durum, guncelleme=simdi(), **ek)
        self.kaydet()

    # ---------------------------------------------------------------- bütçe
    def llm_kaydi(self, bilgi: dict) -> None:
        m = self.durum["maliyet"]
        g, c = bilgi.get("girdi_token") or 0, bilgi.get("cikti_token") or 0
        m["girdi_token"] += g
        m["cikti_token"] += c
        m["llm_cagri"] += 1
        fiyat = self.ayar["llm_fiyat"].get(bilgi.get("saglayici"), {})
        usd = None
        if fiyat.get("girdi") is not None and fiyat.get("cikti") is not None:
            usd = (g * fiyat["girdi"] + c * fiyat["cikti"]) / 1e6
            m["llm_usd"] = round(m["llm_usd"] + usd, 4)
        self.olay("llm", model=bilgi.get("model"), sure_sn=bilgi.get("sure_sn"), girdi=g, cikti=c,
                  dusunme=bilgi.get("dusunme_token"), usd=usd)
        self.butce_kontrol()

    def gpu_kaydi(self, saniye: float, ne: str) -> None:
        m = self.durum["maliyet"]
        m["gpu_sn"] = round(m["gpu_sn"] + saniye, 1)
        usd = saniye / 3600 * self.ayar["gpu_saat_usd"]
        m["gpu_usd"] = round(m["gpu_usd"] + usd, 4)
        self.olay("gpu", ne=ne, saniye=round(saniye, 1), usd=round(usd, 4))
        self.butce_kontrol()

    def butce_kontrol(self) -> None:
        m = self.durum["maliyet"]
        toplam = m["llm_usd"] + m["gpu_usd"]
        if self.ayar["butce_usd"] is not None and toplam > self.ayar["butce_usd"]:
            self.eskale(f"bütçe aşıldı: {toplam:.2f} $ > {self.ayar['butce_usd']} $")
        if self.ayar["azami_token"] is not None and m["girdi_token"] + m["cikti_token"] > self.ayar["azami_token"]:
            self.eskale(f"token sınırı aşıldı: {m['girdi_token'] + m['cikti_token']} > {self.ayar['azami_token']}")

    def llm_baglan(self) -> None:
        """llm.sor'u sarar: her çağrı (hangi modülden gelirse gelsin) günlüğe ve bütçeye yazılır."""
        import llm

        if getattr(llm.sor, "_watcher", False):
            return
        asil = llm.sor

        def sarili(*a, **kw):
            metin, bilgi = asil(*a, **kw)
            self.llm_kaydi(bilgi)
            return metin, bilgi

        sarili._watcher = True
        llm.sor = sarili

    # ---------------------------------------------------------------- eskalasyon
    def bildir(self, ad: str, neden: str, baglam: dict | None = None, komut: str | None = None) -> None:
        """eskalasyon.md'ye insanın bakacağı bir kayıt ekler (aşamayı durdurmaz)."""
        with open(self.proje / "eskalasyon.md", "a", encoding="utf-8") as f:
            f.write(f"\n## {simdi()} — {ad}\n\n{neden}\n")
            if baglam:
                f.write("\n```json\n" + json.dumps(baglam, ensure_ascii=False, indent=1)[:4000] + "\n```\n")
            f.write(f"\n{komut or f'Çözünce: `python watcher.py cozuldu {self.proje} {ad}`'}\n")

    def eskale(self, neden: str, baglam: dict | None = None) -> None:
        ad = self._etkin or "genel"
        self.bildir(ad, neden, baglam)
        self.olay("eskalasyon", neden=neden)
        if self._etkin:
            self.ayarla(self._etkin, "insan_bekliyor", neden=neden)
        raise Eskalasyon(neden)

    # ---------------------------------------------------------------- aşama çalıştırıcı
    def _icerik_kurallarini_uygula(self) -> None:
        """proje.json'daki içerik kuralları (ör. telifli/yetişkin kitapta "cinsel sahneler giyinik ve ima")
        her LLM sistem istemine, video istemine ve kare/video negatif istemine eklenir."""
        import llm
        import shot_list
        import storyboard
        import video_uret

        llm.ICERIK_KURALI = self.ayar.get("icerik_kurallari") or None
        shot_list.VIDEO_PROMPT_EKI = self.ayar.get("video_prompt_eki") or ""
        storyboard.SAHNE_MEKANI = self.ayar.get("sahne_mekani") or {}
        import dogrula
        dogrula.SURE_SINIRI = self.ayar.get("hedef_sure") != 0
        if self.ayar.get("dil") == "en":
            llm.DIL_KURALI = ("The series language is ENGLISH. Write every dialogue line (replik), every action line "
                              "(metin) and every on-screen summary in natural, modern English. This overrides any "
                              "instruction in this prompt that asks for Turkish. JSON keys and enum values stay "
                              "exactly as the schema defines them.")
        video_uret.DIL = self.ayar.get("dil", "tr")
        import kare_uret
        kare_uret.KARE_MODELI = self.ayar.get("kare_modeli") or "ltx"
        ek = self.ayar.get("negatif_ek")
        if ek and ek not in storyboard.NEGATIF:
            storyboard.NEGATIF = f"{storyboard.NEGATIF}, {ek}"
            video_uret.NEGATIF = f"{video_uret.NEGATIF}, {ek}"

    def calistir(self, ad: str, fonk, *, yeniden_dene: int = 1) -> object:
        a = self.asama(ad)
        if a["durum"] in ("tamam", "atlandi"):
            return a.get("sonuc")
        if a["durum"] == "insan_bekliyor":
            raise Eskalasyon(f"{ad} insan bekliyor: {a.get('neden')}")
        self._etkin = ad
        try:
            for deneme in range(yeniden_dene + 1):
                a["deneme"] = a.get("deneme", 0) + 1
                self.ayarla(ad, "calisiyor", baslangic=simdi())
                self.olay("basla", deneme=a["deneme"])
                t = time.time()
                try:
                    sonuc = fonk()
                except (Eskalasyon, DisBekliyor):
                    raise
                except Exception as e:
                    self.olay("hata", hata=f"{type(e).__name__}: {e}", iz=traceback.format_exc(limit=3))
                    if deneme == yeniden_dene:
                        self.eskale(f"{ad} {a['deneme']} denemede başarısız: {type(e).__name__}: {e}")
                    continue
                self.ayarla(ad, "tamam", sure_sn=round(time.time() - t, 1), sonuc=sonuc)
                self.olay("bitti", sure_sn=round(time.time() - t, 1))
                return sonuc
        except DisBekliyor as e:
            self.ayarla(ad, "dis_bekliyor", neden=str(e))
            self.olay("dis_bekliyor", neden=str(e))
            raise
        finally:
            self._etkin = None

    # ---------------------------------------------------------------- kadro
    def kadro_bible(self, bible: dict) -> None:
        for c in bible["characters"]:
            k = self.kadro.setdefault(c["id"], {"ad": c["name"], "ilk_gorunum": None, "bolumler": []})
            k.update(ad=c["name"], rol=c.get("role"), ses_profili="ses_profili" in c,
                     gorsel_tarif=bool(c.get("visual")), lora=k.get("lora", "yok"))
        self.kaydet()

    def kadro_bolum(self, bolum_no: int, bolum: dict) -> list[dict]:
        """Bölümdeki ilk görünümleri işler; bu bölümde ilk kez görünenleri (isim baloncuğu) döndürür."""
        bilinmeyen = sorted({k for s in bolum["shots"] for k in s.get("characters", [])} - set(self.kadro))
        if bilinmeyen:
            self.eskale(f"shot listesinde kadroda olmayan karakter: {', '.join(bilinmeyen)}")
        ilkler = []
        for s in bolum["shots"]:
            for kid in s.get("characters", []):
                k = self.kadro[kid]
                if bolum_no not in k["bolumler"]:
                    k["bolumler"].append(bolum_no)
                if k["ilk_gorunum"] is None or k["ilk_gorunum"]["bolum"] == bolum_no and k["ilk_gorunum"]["shot"] > s["shot"]:
                    k["ilk_gorunum"] = {"bolum": bolum_no, "shot": s["shot"], "zaman_s": s.get("start_s")}
        for kid, k in self.kadro.items():
            if k["ilk_gorunum"] and k["ilk_gorunum"]["bolum"] == bolum_no:
                ilkler.append({"karakter_id": kid, "ad": k["ad"], **k["ilk_gorunum"],
                               "lora": k.get("lora"), "onemli": k.get("rol") not in (None, "figüran", "extra")})
        self.kaydet()
        return sorted(ilkler, key=lambda x: x["shot"])

    # ---------------------------------------------------------------- tür
    def tur_kontrol(self, bolum_no: int, ayarlar: dict) -> list[str]:
        sayac: dict[str, float] = {}
        for s in ayarlar["sahneler"]:
            for t, v in s["tur_karisimi"].items():
                sayac[t] = sayac.get(t, 0) + v
        baskin = max(sayac, key=sayac.get) if sayac else None
        gecmis = self.durum.setdefault("tur_gecmisi", {})
        gecmis[str(bolum_no)] = baskin
        uyarilar = []
        onceki = [t for b, t in gecmis.items() if int(b) < bolum_no and t]
        if onceki:
            dizi = max(set(onceki), key=onceki.count)
            if baskin != dizi:
                uyarilar.append(f"bölüm {bolum_no} baskın türü '{baskin}', dizinin önceki bölümleri '{dizi}'")
        dusuk = [s["sahne_id"] for s in ayarlar["sahneler"] if s.get("guven", 1) < 0.5]
        if dusuk:
            uyarilar.append(f"düşük tür güveni: {', '.join(dusuk)}")
        if any(not s.get("lora") for s in ayarlar["sahneler"]):
            uyarilar.append("tür LoRA'sı yok (LoRA kütüphanesi ertelendi); taban modelle üretilecek")
        for u in uyarilar:
            self.olay("tur_uyari", uyari=u)
        self.kaydet()
        return uyarilar

    # ---------------------------------------------------------------- özet
    def ozet(self) -> str:
        m = self.durum["maliyet"]
        satirlar = [f"Proje: {self.ayar.get('dizi_id')} ({self.proje})",
                    f"Maliyet: LLM {m['llm_usd']:.2f} $ ({m['llm_cagri']} çağrı, {m['girdi_token']}+{m['cikti_token']} token), "
                    f"GPU {m['gpu_usd']:.2f} $ ({m['gpu_sn']:.0f} sn)"
                    + (f" / bütçe {self.ayar['butce_usd']} $" if self.ayar["butce_usd"] is not None else "")]
        simge = {"tamam": "✓", "hata": "✗", "dis_bekliyor": "…", "insan_bekliyor": "!", "calisiyor": "▶",
                 "atlandi": "-", "bekliyor": " ", "yeniden": "↻"}
        for ad, a in self.durum["asamalar"].items():
            ek = a.get("neden") or ""
            satirlar.append(f"  [{simge.get(a['durum'], '?')}] {ad:28s} {a['durum']:15s} deneme {a.get('deneme', 0)}"
                            + (f"  {a.get('sure_sn')} sn" if a.get("sure_sn") else "") + (f"  — {ek[:90]}" if ek else ""))
        ilkler = [f"{k['ad']} (b{k['ilk_gorunum']['bolum']} shot {k['ilk_gorunum']['shot']})"
                  for k in self.kadro.values() if k.get("ilk_gorunum")]
        if ilkler:
            satirlar.append("Kadro ilk görünümler: " + ", ".join(ilkler))
        return "\n".join(satirlar)


# ================================================================ boru hattı

def bolum_klasoru(w: Watcher, n: int) -> Path:
    k = w.proje / f"b{n:02d}"
    k.mkdir(parents=True, exist_ok=True)
    return k


def asama_bible(w: Watcher) -> dict:
    import kitap_bible as kb

    def is_():
        hedef = w.proje / "bible.json"
        if hedef.exists():
            bible = oku(hedef)
        else:
            metin = kb.temizle((w.proje / w.ayar["kitap"]).read_text(encoding="utf-8")
                               if not Path(w.ayar["kitap"]).is_absolute() else Path(w.ayar["kitap"]).read_text(encoding="utf-8"))
            parcalar = kb.parcala(metin, w.ayar.get("parca", 8000))
            ara = w.proje / "bible_parcalar.json"
            ozetler = oku(ara) or kb.hepsini_ozetle(parcalar, w.ayar["saglayici"], ara_klasor=w.proje / "bible_parcalar")
            yaz(ara, ozetler)
            kaynak = {k: w.ayar[k] for k in ("eser", "yazar", "lisans")}
            bible, hatalar = kb.bible_uret(ozetler, w.ayar["dizi_id"], kaynak, w.ayar["bolum_sayisi"],
                                           w.ayar["format"], w.ayar["saglayici"])
            yaz(hedef, bible)
            if hatalar:
                w.eskale("bible doğrulamadan geçmedi", {"hatalar": hatalar})
        w.kadro_bible(bible)
        return {"karakter": len(bible["characters"]), "mekan": len(bible["locations"])}

    w.calistir("bible", is_)
    return oku(w.proje / "bible.json")


def asama_lora_blueprint(w: Watcher, bible: dict) -> None:
    """Bible'ın arkasından: LoRA eğitilecek karakter/nesne/mekân planı. Bölüm üretimini bekletmez; hata olay olarak kalır."""
    import lora_blueprint as lb

    def is_():
        hedef = w.proje / "lora_blueprint.json"
        if not hedef.exists():
            try:
                bp = lb.uret(bible, w.ayar["saglayici"], ham_yol=w.proje / "lora_blueprint_ham.json")
            except Exception as e:  # LoRA planı olmadan da bölüm üretilebilir
                w.olay("lora_blueprint_hata", hata=f"{type(e).__name__}: {e}")
                return {"hata": str(e)[:200]}
            yaz(hedef, bp)
            lb.md_yaz(bp, w.proje / "lora_blueprint.md")
        bp = oku(hedef)
        for v in bp["varliklar"]:
            if v["tur"] == "karakter" and v["bible_id"] in w.kadro and w.kadro[v["bible_id"]].get("lora") in (None, "yok"):
                w.kadro[v["bible_id"]]["lora"] = f"planlandi:{v['tetikleyici']}"
        w.kaydet()
        return bp["ozet"]

    sonuc = w.calistir("lora_blueprint", is_)
    if isinstance(sonuc, dict) and "hata" in sonuc:
        w.ayarla("lora_blueprint", "hata", neden=sonuc["hata"])  # sonraki çalıştırmada yeniden denenir


def asama_plan(w: Watcher, bible: dict, n: int) -> dict:
    import senaryo_llm

    k = bolum_klasoru(w, n)

    def is_():
        if not (k / "plan.json").exists():
            onceki = [oku(w.proje / f"b{i:02d}" / "plan.json") for i in range(1, n)]
            if any(p is None for p in onceki):
                raise DisBekliyor(f"önceki bölüm planları eksik (1..{n - 1})")
            plan, hatalar, uyarilar = senaryo_llm.plan_uret(bible, n, onceki, w.ayar["format"], w.ayar.get("hedef_sure"),
                                                            w.ayar["saglayici"], kaynak=kaynak_metin(w, bible, n))
            yaz(k / "plan.json", plan)
            if hatalar:
                w.eskale("bölüm planı düzeltme turundan sonra da hatalı", {"hatalar": hatalar})
        plan = oku(k / "plan.json")
        return {"sahne": len(plan["sahneler"]), "sure_sn": sum(s.get("tahmini_sure_sn", 0) for s in plan["sahneler"])}

    w.calistir(f"b{n:02d}.plan", is_)
    return oku(k / "plan.json")


def bible_bekleyen(w: Watcher, n: int) -> list[str]:
    """n'den önceki bölümlerin onay bekleyen bible önerileri (sonraki plan güncel bible'ı görmeli)."""
    return [f"b{i:02d}.bible_guncelleme" for i in range(1, n)
            if w.asama(f"b{i:02d}.bible_guncelleme")["durum"] == "insan_bekliyor"]


def bible_uygula(w: Watcher, n: int, oneri: dict, not_: str = "") -> list[str]:
    """Öneriyi bible.json'a yazar; hata varsa bible'a dokunmaz ve hataları döndürür."""
    import bible_guncelle as bg

    hedef = w.proje / "bible.json"
    bible = oku(hedef)
    yeni, hatalar, uyarilar = bg.uygula(bible, oneri, not_)
    if hatalar:
        return hatalar
    yedek = hedef.with_name(f"bible.json.yedek_b{n:02d}")
    if not yedek.exists():
        yaz(yedek, bible)
    yaz(hedef, yeni)
    yol = w.proje / f"b{n:02d}" / "bible_oneri.json"
    yaz(yol, {**oneri, "durum": "onaylandi", "onay_zamani": simdi(), "onay_notu": not_})
    w.kadro_bible(yeni)
    w.ayarla(f"b{n:02d}.bible_guncelleme", "tamam", neden="", onay_notu=not_,
             sonuc={"degisiklik": len(oneri["degisiklikler"]), "uyari": uyarilar})
    w.olay("bible_guncellendi", bolum=n, degisiklik=len(oneri["degisiklikler"]), uyarilar=uyarilar)
    return []


def asama_bible_guncelleme(w: Watcher, bible: dict, plan: dict, n: int) -> dict:
    """Planın bible_degisiklikleri -> insan onaylı öneri. Güncel bible'ı döndürür; bölüm yalnızca öneri
    bu bölümün kullandığı yeni bir kaydı içeriyorsa durur (kare/video o kaydın visual'ına muhtaç)."""
    import bible_guncelle as bg
    from llm import sor_json

    ad = f"b{n:02d}.bible_guncelleme"
    if w.asama(ad)["durum"] in ("tamam", "atlandi"):
        return oku(w.proje / "bible.json")
    if not plan.get("bible_degisiklikleri"):
        w.ayarla(ad, "tamam", sonuc={"degisiklik": 0})
        return bible
    yol = bolum_klasoru(w, n) / "bible_oneri.json"
    komut = f"python watcher.py onay {w.proje} bible --bolum {n}"
    if not yol.exists():
        w._etkin = ad
        try:
            oneri = bg.oneri_hazirla(plan, bible, lambda s, u: sor_json(s, u, w.ayar["saglayici"]))
        finally:
            w._etkin = None
        yaz(yol, oneri)
        yol.with_suffix(".md").write_text(bg.md(oneri, komut), encoding="utf-8")
        w.olay("bible_onerisi", bolum=n, degisiklik=len(oneri["degisiklikler"]), engelleyici=oneri["engelleyici"])
        if w.ayar.get("bible_otomatik_onay"):
            hatalar = bible_uygula(w, n, oneri, "otomatik onay (proje.json bible_otomatik_onay)")
            if not hatalar:
                return oku(w.proje / "bible.json")
            oneri["sorunlar"] = hatalar  # otomatik uygulanamadı: insana düşer
            yaz(yol, oneri)
        ozet = [f"{o['tur']} {o.get('hedef_id') or ''}: {o.get('aciklama', '')}" for o in oneri["degisiklikler"]]
        w.bildir(ad, f"Bölüm {n} planı bible'ı değiştiriyor; öneri: {yol.with_suffix('.md')}",
                 {"degisiklikler": ozet, "sorunlar": oneri.get("sorunlar", [])},
                 f"İnceleyip onaylayın: `{komut}` (reddetmek için sonuna `--reddet`)")
        w.ayarla(ad, "insan_bekliyor", neden=f"bible değişiklik önerisi onay bekliyor: {yol.with_suffix('.md')}")
    oneri = oku(yol)
    if oneri.get("engelleyici"):
        raise Eskalasyon(f"{ad}: bu bölümde kullanılan yeni kayıtlar bible'a yazılmadan üretim sürmez ({komut})")
    return bible


def bible_onayla(w: Watcher, n: int, not_: str = "", reddet: bool = False) -> int:
    ad = f"b{n:02d}.bible_guncelleme"
    yol = w.proje / f"b{n:02d}" / "bible_oneri.json"
    oneri = oku(yol)
    if oneri is None:
        print(f"{yol} yok: bölüm {n} için bible önerisi üretilmemiş")
        return 2
    if reddet:
        yaz(yol, {**oneri, "durum": "reddedildi", "onay_notu": not_})
        w.ayarla(ad, "atlandi", neden="", onay_notu=not_)
        w.olay("bible_onerisi_reddedildi", bolum=n, not_=not_)
        print(f"{ad} reddedildi; bible değişmedi")
        return 0
    hatalar = bible_uygula(w, n, oneri, not_)
    if hatalar:
        print("Bible güncellenmedi; bible_oneri.json'u düzeltip yeniden onaylayın:")
        for h in hatalar:
            print(f"   HATA   {h}")
        return 1
    w.olay("insan_onayi", ne=ad, not_=not_)
    print(f"{ad} onaylandı; bible.json güncellendi")
    return 0


def kaynak_metin(w: Watcher, bible: dict, n: int) -> str | None:
    """Bölüm dökümündeki kaynak olayların (ör. "1.3" -> 1. parça) kitap parçalarının ham metni."""
    import kitap_bible as kb

    dokum = next((b for b in bible.get("bolum_dokumu", []) if b["bolum_no"] == n), None)
    if not dokum or not w.ayar.get("kaynak_metin", True):
        return None
    yol = Path(w.ayar["kitap"]) if Path(w.ayar["kitap"]).is_absolute() else w.proje / w.ayar["kitap"]
    parcalar = kb.parcala(kb.temizle(yol.read_text(encoding="utf-8")), w.ayar.get("parca", 8000))
    nolar = sorted({int(str(o).split(".")[0]) for o in dokum.get("kaynak_olaylar", [])} or
                   set(range(dokum["kitap_parcalari"][0], dokum["kitap_parcalari"][-1] + 1)))
    return "\n\n".join(parcalar[i - 1] for i in nolar if 0 < i <= len(parcalar)) or None


def asama_screenplay(w: Watcher, bible: dict, plan: dict, n: int) -> dict[str, dict]:
    from dogrula_sahne import dogrula_sahne
    from kitap_bible import ses_profilleri
    from llm import sor_json
    from prompt_olustur import screenplay_mesajlari

    k = bolum_klasoru(w, n)
    profiller = ses_profilleri(bible)
    sahneler: dict[str, dict] = {}
    onceki = None
    for ps in plan["sahneler"]:
        sid = ps["sahne_id"]
        hedef = k / f"sahne_{sid}.json"

        def is_(sid=sid, hedef=hedef, onceki=onceki):
            if not hedef.exists():
                kaynak = kaynak_metin(w, bible, n)
                m = screenplay_mesajlari(plan, sid, profiller, onceki_sahne=onceki, kaynak=kaynak)
                sahne, _ = sor_json(m["system"], m["user"], w.ayar["saglayici"])
                hatalar, _ = dogrula_sahne(sahne, plan)
                if hatalar:
                    m = screenplay_mesajlari(plan, sid, profiller, onceki_sahne=onceki, duzeltme=sahne, kaynak=kaynak)
                    sahne, _ = sor_json(m["system"], m["user"], w.ayar["saglayici"])
                    hatalar, _ = dogrula_sahne(sahne, plan)
                yaz(hedef, sahne)
                if hatalar:
                    w.eskale(f"{sid} sahnesi düzeltme turundan sonra da hatalı", {"hatalar": hatalar})
            h, u = dogrula_sahne(oku(hedef), plan)
            return {"hata": len(h), "uyari": len(u)}

        w.calistir(f"b{n:02d}.screenplay.{sid}", is_)
        sahneler[sid] = onceki = oku(hedef)
    return sahneler


def asama_tur(w: Watcher, plan: dict, sahneler: dict, n: int) -> dict:
    import tur_sapta
    from llm import sor_json

    k = bolum_klasoru(w, n)

    def is_():
        if not (k / "tur_ayarlari.json").exists():
            m = tur_sapta.prompt_olustur(plan, sahneler)
            cevap, _ = sor_json(m["system"], m["user"], w.ayar["saglayici"])
            hatalar, _ = tur_sapta.dogrula_tur(cevap, plan)
            if hatalar:
                cevap, _ = sor_json(m["system"], m["user"] + "\n\nÖnceki cevabın hataları:\n- " + "\n- ".join(hatalar),
                                    w.ayar["saglayici"])
                hatalar, _ = tur_sapta.dogrula_tur(cevap, plan)
                if hatalar:
                    w.eskale("tür saptama doğrulamadan geçmedi", {"hatalar": hatalar})
            yaz(k / "tur.json", cevap)
            yaz(k / "tur_ayarlari.json", tur_sapta.ayarlari_uret(cevap, plan, tur_sapta.profilleri_yukle()))
        return {"uyarilar": w.tur_kontrol(n, oku(k / "tur_ayarlari.json"))}

    w.calistir(f"b{n:02d}.tur", is_)
    return oku(k / "tur_ayarlari.json")


def asama_s2s(w: Watcher, bible: dict, sahneler: dict, n: int) -> dict[str, str]:
    """İsteğe bağlı (proje.json "script2shot": true): eğitilmiş shot list modeli v5'ten kamera önerisi.

    Türkçe sahneler İngilizce Fountain'e çevrilir (LLM), v5 GPU pod'unda çalışır (dışarıda; çıktı gelene
    kadar aşama dis_bekliyor), sonuç shot list LLM'ine öneri olarak verilir. Bkz. script2shot_kopru.py."""
    if not w.ayar.get("script2shot"):
        return {}
    import script2shot_kopru as s2s

    k = bolum_klasoru(w, n)

    def is_():
        if not (k / "s2s_girdi.jsonl").exists():
            s2s.girdi_hazirla(k, sahneler, bible, w.ayar["saglayici"])
            w.olay("s2s_girdi", sahne=len(sahneler))
        if not (k / "s2s_cikti.jsonl").exists():
            raise DisBekliyor(
                f"script2shot v5 çıktısı bekleniyor: {k / 's2s_girdi.jsonl'} dosyasını eğitim pod'una yükleyip "
                "'python cikar_v3.py --girdi s2s_girdi.jsonl --cikti s2s_cikti.jsonl --tekrar 3 --cekim-sayisi serbest' "
                f"çalıştırın, çıktıyı {k / 's2s_cikti.jsonl'} olarak indirin. Atlamak için: "
                f"python watcher.py cozuldu {w.proje} b{n:02d}.s2s --atla")
        oneri = s2s.oneriler(k, bible)
        eksik = sorted(set(sahneler) - set(oneri))
        if eksik:
            w.olay("s2s_eksik", sahneler=eksik)  # geçersiz çıktı: o sahneler öneri olmadan yazılır
        return {"oneri": len(oneri), "eksik": eksik}

    w.calistir(f"b{n:02d}.s2s", is_)
    yol = k / "s2s_oneri.json"
    return oku(yol)["metin"] if yol.exists() and w.asama(f"b{n:02d}.s2s")["durum"] == "tamam" else {}


def asama_shot(w: Watcher, plan: dict, sahneler: dict, tur: dict, n: int,
               oneriler: dict[str, str] | None = None) -> dict:
    import shot_list
    from llm import sor_json

    k = bolum_klasoru(w, n)
    bloklar = []
    oneriler = oneriler or {}
    for ps in plan["sahneler"]:
        sid = ps["sahne_id"]
        hedef = k / f"shots_{sid}.json"

        def is_(sid=sid, hedef=hedef):
            if not hedef.exists():
                # v5 iskeleti (proje "s2s_iskelet", varsayılan açık): çekim bölmeyi tamamen v5 yapar
                yapi = (oku(k / "s2s_oneri.json") or {}).get("yapi", {}).get(sid) if w.ayar.get("s2s_iskelet", True) else None
                iskelet = shot_list.iskelet_duz(yapi, sahneler[sid]) if yapi else None
                m = shot_list.prompt_olustur(sahneler[sid], tur, kamera_onerisi=oneriler.get(sid), iskelet=iskelet)
                def sabitle(c, s=sahneler[sid]):  # scene/location sahneden belli; LLM'in biçim hatası
                    for sh in c.get("shots", []):     # (In His Shadows: 'IC_mekan_kulup') zinciri durdurmasın
                        sh["scene"], sh["location"] = s["sahne_id"], s["baslik_satiri"]["mekan_id"]
                    return shot_list.iskeleti_uygula(c, iskelet) if iskelet else c

                cevap, _ = sor_json(m["system"], m["user"], w.ayar["saglayici"])
                hatalar, _ = shot_list.dogrula_shot(sabitle(cevap), sahneler[sid], iskelet=iskelet)
                if hatalar:
                    cevap, _ = sor_json(m["system"], m["user"] + "\n\nÖnceki cevabın hataları (düzelt):\n- "
                                        + "\n- ".join(hatalar) + "\n\nÖnceki cevap:\n" + json.dumps(cevap, ensure_ascii=False),
                                        w.ayar["saglayici"])
                    hatalar, _ = shot_list.dogrula_shot(sabitle(cevap), sahneler[sid], iskelet=iskelet)
                    if hatalar:
                        w.eskale(f"{sid} shot listesi doğrulamadan geçmedi", {"hatalar": hatalar})
                yaz(hedef, shot_list.video_hazirla(cevap, tur))
            return {"plan": len(oku(hedef)["shots"])}

        w.calistir(f"b{n:02d}.shot.{sid}", is_)
        bloklar.append(oku(hedef))

    def birlestir():
        bolum = shot_list.birlestir(plan, bloklar)
        yaz(k / "bolum_shots.json", bolum)
        ilkler = w.kadro_bolum(n, bolum)
        etiketsiz = {c["id"] for c in oku(w.proje / "bible.json").get("characters", [])
                     if c.get("isim_etiketi") is False}
        ilkler = [dict(x, ad=re.sub(r"\s*\(.*?\)", "", x["ad"]).strip()) for x in ilkler
                  if x["karakter_id"] not in etiketsiz]
        yaz(k / "isim_baloncuklari.json", ilkler)  # 9 · Ses ve grafik aşaması okuyacak
        return {"plan": len(bolum["shots"]), "sure_s": bolum["shots"][-1]["end_s"], "ilk_gorunum": len(ilkler)}

    w.calistir(f"b{n:02d}.birlestir", birlestir)
    return oku(k / "bolum_shots.json")


def asama_previz(w: Watcher, sahneler: dict, n: int, secilen: list[str]) -> None:
    import previz

    k = bolum_klasoru(w, n)
    for sid in secilen:
        if sid not in sahneler:
            continue
        cikti = k / f"previz_{sid}"

        def is_(sid=sid, cikti=cikti):
            cikti.mkdir(exist_ok=True)
            yaz(cikti / "sahne.json", sahneler[sid])
            kod = previz.main(["hepsi", str(cikti / "sahne.json"), str(k / f"shots_{sid}.json"), "--cikti", str(cikti),
                               "--saglayici", w.ayar["saglayici"]])
            r = oku(cikti / "previz_juri.json", {})
            if kod == 2:
                raise RuntimeError("previz durdu (blender_log.txt'ye bak)")
            if kod == 1:  # jüri azami turda da onaylamadı: kurgu yine previz karesini kullanabilir
                w.olay("previz_ret", sahne=sid, geri_bildirim=r.get("geri_bildirim", [])[:5])
            return {"karar": r.get("karar"), "gecen": sum(1 for s in r.get("shots", []) if s.get("gecti")),
                    "toplam": len(r.get("shots", []))}

        w.calistir(f"b{n:02d}.previz.{sid}", is_, yeniden_dene=0)


def asama_kare(w: Watcher, bolum: dict, bible: dict, tur: dict, n: int) -> None:
    k = bolum_klasoru(w, n)

    def is_():
        url = os.environ.get("COMFY_URL") or w.ayar.get("comfy_url")
        if not url:
            raise DisBekliyor("COMFY_URL yok: storyboard kareleri için ComfyUI (LTX) pod'u gerekli")
        import kare_uret

        t = time.time()
        r = kare_uret.uret(bolum, k / "kareler", bible, tur, previz=k, comfy_url=url)
        w.gpu_kaydi(time.time() - t, "storyboard kareleri")
        hatali = [x["shot"] for x in r["kareler"] if x["durum"].startswith("hata")]
        if hatali:
            raise RuntimeError(f"kare üretilemeyen planlar: {hatali}")
        return {"kare": len(r["kareler"])}

    w.calistir(f"b{n:02d}.kare", is_, yeniden_dene=0)


def asama_video(w: Watcher, bolum: dict, n: int, animatik: bool) -> list[int]:
    k = bolum_klasoru(w, n)
    klipler = k / "klipler"
    from kurgu import kaynak_bul

    eksik = [s["shot"] for s in bolum["shots"] if kaynak_bul(s, klipler, None, None)[0] != "klip"]
    url = os.environ.get("COMFY_URL") or w.ayar.get("comfy_url")

    def is_():
        nonlocal eksik
        if eksik and url:
            import video_uret

            t = time.time()
            r = video_uret.uret(bolum, oku(w.proje / "bible.json"), klipler, k / "kareler", url, numaralar=eksik)
            w.gpu_kaydi(time.time() - t, f"video klipleri ({len(eksik)})")
            eksik = [s["shot"] for s in bolum["shots"] if kaynak_bul(s, klipler, None, None)[0] != "klip"]
            if eksik:
                w.olay("video_eksik", shots=eksik,
                       hatalar={n: x["durum"] for n, x in r["klipler"].items() if x["durum"].startswith("hata")})
        if eksik and not animatik:
            raise DisBekliyor(f"{len(eksik)} plan için klip yok ({klipler}); h3_toplu_uret.py --kareler "
                              f"{k / 'kareler'} ile üretip buraya koy: {eksik}")
        return {"klip": len(bolum["shots"]) - len(eksik), "eksik": eksik}

    w.calistir(f"b{n:02d}.video", is_, yeniden_dene=0)
    return eksik


def asama_juri1(w: Watcher, bolum: dict, bible: dict, tur: dict, n: int) -> None:
    import juri1
    from kurgu import kaynak_bul

    k = bolum_klasoru(w, n)
    klipler = k / "klipler"
    for s in bolum["shots"]:
        tur_, klip = kaynak_bul(s, klipler, None, None)
        if tur_ != "klip":
            continue
        ad = f"b{n:02d}.juri1.shot{s['shot']:02d}"

        def is_(s=s, klip=klip, ad=ad):
            r = juri1.degerlendir([s], bible, klip, tur_ayarlari=tur, deneme=w.asama(ad)["deneme"],
                                  kare_klasoru=k / "juri1_kareler", saglayici=w.ayar["saglayici"])
            yaz(k / "juri1" / f"shot_{s['shot']:02d}.json", r)
            if r["karar"] == "insana":
                w.eskale(f"shot {s['shot']} 1. jüriden {juri1.AZAMI_DENEME} denemede geçmedi", {"gerekce": r["gerekce"]})
            if r["karar"] == "yeniden_uret":
                raise DisBekliyor(f"shot {s['shot']} yeniden üretilmeli: {r['geri_bildirim']}")
            return {"puan": r["agirlikli_puan"]}

        w.calistir(ad, is_, yeniden_dene=0)


def asama_kurgu(w: Watcher, bolum: dict, n: int) -> Path:
    import kurgu

    k = bolum_klasoru(w, n)
    video = k / f"bolum{n:02d}.mp4"
    ad = f"b{n:02d}.kurgu"
    juri = oku(k / "juri2.json")
    duzelt = w.asama(ad)["durum"] == "yeniden" and juri and juri.get("karar") == "ret"

    def is_():
        import kurgu_duzelt
        nonlocal bolum
        sonuc = {}
        if duzelt:
            # 2. jüri reddetti: önceki kurguyu sakla, jüri notlarından GPU'suz kurgu kararı üret ve uygula.
            tur = w.asama(ad)["deneme"]
            # Jüri zamanları önceki kurguya göre: yeni karar o kurgunun üstüne üretilir, sonra plan bazında birleşir.
            onceki_yol = max(k.glob("kurgu_karari_t*.json"), default=None, key=lambda p: p.stat().st_mtime)
            onceki_karar = oku(onceki_yol) if onceki_yol else {"kesimler": []}
            kesik = kurgu_duzelt.uygula(bolum, onceki_karar)
            yeni = kurgu_duzelt.karar_uret(kesik, juri, k / "klipler", w.ayar["saglayici"])
            karar = kurgu_duzelt.birlestir(onceki_karar, yeni)
            yaz(k / f"kurgu_karari_t{tur}.json", karar)
            onceki = f"{video.stem}_t{tur - 1}"
            for ek in (".mp4", ".srt", "_kurgu.json"):
                if (k / f"{video.stem}{ek}").exists():
                    os.replace(k / f"{video.stem}{ek}", k / f"{onceki}{ek}")
            os.replace(k / "juri2.json", k / f"juri2_t{tur - 1}.json")
            w.olay("kurgu_karari", kesim=len(karar.get("kesimler", [])), kapsam_disi=karar.get("kapsam_disi"))
            sonuc["kesim"] = len(karar.get("kesimler", []))
        karar_yolu = max(k.glob("kurgu_karari_t*.json"), default=None, key=lambda p: p.stat().st_mtime)
        if karar_yolu:
            bolum = kurgu_duzelt.uygula(bolum, oku(karar_yolu))
            yaz(k / "bolum_kurgu_shots.json", bolum)
        # Altyazı burada gömülmez: son kurgu (renk + altyazı + isim baloncuğu + ses miksi) ekler
        r = kurgu.kurgula(bolum, video, k / "klipler", k / "kareler", k, gom=False)
        return dict(sonuc, sure_s=r["sure_s"], plan=len(bolum["shots"]), kaynaklar=r["kaynak_sayilari"],
                    uyari=len(r["uyarilar"]))

    w.calistir(ad, is_)
    kurgulu = oku(k / "bolum_kurgu_shots.json")
    return video, (kurgulu or bolum)


def asama_juri2(w: Watcher, bolum: dict, video: Path, n: int, hazir_cevap: dict | None = None) -> dict:
    import juri2

    k = bolum_klasoru(w, n)
    ad = f"b{n:02d}.juri2"

    def is_():
        tribe = oku(k / f"bolum{n:02d}_tribe.json")
        if tribe is None:
            w.olay("tribe_yok", neden="TRIBE v2 çıktısı yok (GPU'da tribe_calistir.py); jüri onsuz puanlıyor")
        r = juri2.degerlendir(video, bolum, oku(video.with_name(video.stem + "_kurgu.json")), tribe,
                              w.ayar["saglayici"], hazir_cevap)
        yaz(k / "juri2.json", r)
        if r["karar"] == "ret":
            deneme = w.asama(ad)["deneme"]
            baglam = {"genel": r["genel"], "nedenler": r["nedenler"], "yeniden": r["yeniden"]}
            # Senaryo sorunu ancak yüksek ciddiyetliyse doğrudan insana gider; orta/düşük senaryo notlarında önce
            # GPU'suz kurgu turu denenir (tekrar eden bekleyişler çoğu zaman kesmeyle çözülür).
            senaryo_agir = any(s.get("asama") == "senaryo" and s.get("ciddiyet") == "yuksek" for s in r.get("sorunlar", []))
            if senaryo_agir or deneme >= w.ayar["juri2_azami_ret"]:
                w.eskale(f"2. jüri reddetti (deneme {deneme})", baglam)
            # Düzeltilecek aşamalar işaretlenir; video/lip_sync GPU ister, kurgu/shot_list yeniden koşar.
            for asama, shots in r["yeniden"].items():
                w.olay("yeniden_isaret", hedef=asama, shots=shots)
            w.durum["asamalar"][f"b{n:02d}.kurgu"]["durum"] = "yeniden"
            raise DisBekliyor(f"2. jüri ret: {'; '.join(r['nedenler'])} → {r['yeniden']}")
        return {"genel": r["genel"], "puanlar": r["puanlar"]}

    w.calistir(ad, is_, yeniden_dene=0)
    return oku(k / "juri2.json")


def asama_ses(w: Watcher, bolum: dict, video: Path, n: int) -> None:
    """Müzik yönetmeni planı (LLM) + müzik/SFX üretimi (ComfyUI). GPU yoksa plan yazılır, üretim sonraya kalır;
    bölüm müziksiz devam eder (sonraki çalıştırmada GPU varsa eksikler üretilir)."""
    import muzik_yonetmeni
    import ses_uret

    k = bolum_klasoru(w, n)
    ad = f"b{n:02d}.ses"
    url = os.environ.get("COMFY_URL") or w.ayar.get("comfy_url")
    a = w.asama(ad)
    if a["durum"] == "tamam" and (a.get("sonuc") or {}).get("eksik") and url:
        w.ayarla(ad, "yeniden", neden="GPU geldi: eksik müzik/SFX üretilecek")
    plan0, rapor0 = oku(k / "muzik_plani.json"), oku(video.with_name(video.stem + "_kurgu.json"))
    if a["durum"] == "tamam" and plan0 and rapor0 and abs(plan0.get("sure_s", 0) - rapor0["sure_s"]) > 0.05:
        w.ayarla(ad, "yeniden", neden="kurgu değişti: müzik/SFX zamanları yeni kurguya taşınacak")

    def is_():
        rapor = oku(video.with_name(video.stem + "_kurgu.json"))
        plan_yolu = k / "muzik_plani.json"
        plan = oku(plan_yolu)
        if plan is not None and abs(plan.get("sure_s", 0) - rapor["sure_s"]) > 0.05:
            # Kurgu değişti: planın üretildiği kurgunun plan zamanları biliniyorsa sesleri yeni kurguya kaydır
            # (GPU'suz; müzik yeniden üretilmez). Bilinmiyorsa önceki turların raporlarında süresi tutan olanı ara.
            eski = plan.get("kurgu_shots")
            if eski is None:
                for p in sorted(k.glob(f"{video.stem}_t*_kurgu.json"), key=lambda p: p.stat().st_mtime, reverse=True):
                    r0 = oku(p)
                    if abs(r0["sure_s"] - plan.get("sure_s", 0)) <= 0.05:
                        eski = r0["shots"]
                        break
            if eski is not None:
                yaz(k / f"muzik_plani_{int(plan.get('sure_s', 0))}s.json", plan)  # öncekini sakla
                plan = muzik_yonetmeni.zamanlari_tasi(plan, eski, rapor["shots"], rapor["sure_s"])
                yaz(plan_yolu, plan)
                w.olay("muzik_kaydirildi", muzik=len(plan["muzik"]), sfx=len(plan["sfx"]))
            else:
                plan = None
        if plan is None:
            plan = muzik_yonetmeni.uret(bolum, rapor, oku(w.proje / "bible.json"), oku(k / "tur_ayarlari.json"),
                                        w.ayar["saglayici"])
            yaz(plan_yolu, plan)
            for f in (k / "ses").glob("*.flac"):
                f.unlink()  # eski plana göre üretilmiş sesler geçersiz
        istenen = [m["id"] for m in plan["muzik"]] + [s["id"] for s in plan["sfx"]]
        if url:
            t = time.time()
            ses_uret.uret(plan, k / "ses", url)
            w.gpu_kaydi(time.time() - t, f"müzik + SFX ({len(istenen)})")
        else:
            w.olay("ses_bekliyor", neden="COMFY_URL yok: müzik/SFX üretimi GPU bekliyor", adet=len(istenen))
        eksik = [i for i in istenen if not (k / "ses" / f"{i}.flac").exists()]
        return {"muzik": len(plan["muzik"]), "sfx": len(plan["sfx"]), "eksik": len(eksik)}

    w.calistir(ad, is_)


def asama_son_kurgu(w: Watcher, bolum: dict, video: Path, n: int) -> Path:
    import son_kurgu as sk

    k = bolum_klasoru(w, n)
    son = video.with_name(video.stem + "_son.mp4")
    ad = f"b{n:02d}.son_kurgu"
    if w.asama(ad)["durum"] == "tamam" and (not son.exists() or son.stat().st_mtime < video.stat().st_mtime
                                             or w.asama(f"b{n:02d}.ses").get("guncelleme", "") > w.asama(ad).get("guncelleme", "")):
        w.ayarla(ad, "yeniden", neden="kurgu ya da ses değişti")

    def is_():
        r = sk.son_kurgu(video, oku(video.with_name(video.stem + "_kurgu.json")), oku(w.proje / "bible.json"), son,
                         sk.sahne_zamanlari(k), video.with_suffix(".srt"), oku(k / "isim_baloncuklari.json"),
                         oku(k / "muzik_plani.json"), k / "ses", bolum["shots"])
        return {"baloncuk": len(r["baloncuklar"]), "muzik": r["muzik_girisi"], "sfx": r["sfx"], "uyari": len(r["uyarilar"])}

    w.calistir(ad, is_)
    return son


def bolum_calistir(w: Watcher, n: int, animatik: bool = False, previz_sahneleri: list[str] | None = None,
                   juri2_cevap: dict | None = None, dur: str | None = None, juri1: bool = True) -> int:
    if w.asama("baslangic_onayi")["durum"] != "tamam":
        print("Başlangıç onayı yok: önce `watcher.py onay <proje> baslangic` (kitap ve lisans insan kontrolünden geçmeli).")
        w.ayarla("baslangic_onayi", "insan_bekliyor", neden="kitap + lisans onayı bekleniyor")
        return 3
    w.llm_baglan()
    try:
        bible = asama_bible(w)
        asama_lora_blueprint(w, bible)
        bekleyen = bible_bekleyen(w, n)
        if bekleyen and not (bolum_klasoru(w, n) / "plan.json").exists():
            raise Eskalasyon(f"önceki bölümlerin bible önerileri onay bekliyor: {', '.join(bekleyen)} "
                             f"(python watcher.py onay {w.proje} bible --bolum N)")
        plan = asama_plan(w, bible, n)
        bible = asama_bible_guncelleme(w, bible, plan, n)
        sahneler = asama_screenplay(w, bible, plan, n)
        tur = asama_tur(w, plan, sahneler, n)
        oneriler = asama_s2s(w, bible, sahneler, n)
        bolum = asama_shot(w, plan, sahneler, tur, n, oneriler)
        if dur == "birlestir":
            print(f"Bölüm {n}: birleştirmede durduruldu (--dur birlestir)")
            return 0
        if not previz_sahneleri and w.ayar.get("previz", True) and not os.environ.get("PREVIZ_KAPALI"):
            previz_sahneleri = sorted(sahneler)
        if previz_sahneleri:
            asama_previz(w, sahneler, n, previz_sahneleri)
        try:
            asama_kare(w, bolum, bible, tur, n)
        except DisBekliyor:
            if not animatik:
                raise
        if dur == "kare":
            print(f"Bölüm {n}: kare aşamasında durduruldu (--dur kare)")
            return 0
        asama_video(w, bolum, n, animatik)
        if juri1:
            asama_juri1(w, bolum, bible, tur, n)
        video, kurgulu = asama_kurgu(w, bolum, n)
        asama_ses(w, kurgulu, video, n)
        video = asama_son_kurgu(w, kurgulu, video, n)
        asama_juri2(w, kurgulu, video, n, juri2_cevap)
        w.ayarla(f"b{n:02d}.son_onayi", "insan_bekliyor", neden=f"yayın onayı: {video}")
        print(f"Bölüm {n} insan onayına hazır: {video}")
        return 0
    except Eskalasyon as e:
        print(f"ESKALASYON: {e}  (bkz. {w.proje / 'eskalasyon.md'})")
        return 4
    except DisBekliyor as e:
        print(f"DIŞ KAYNAK BEKLENİYOR: {e}")
        return 5
    finally:
        w.kaydet()


# ================================================================ CLI

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Kitaptan diziye genel watcher")
    alt = ap.add_subparsers(dest="komut", required=True)
    p = alt.add_parser("yeni")
    p.add_argument("proje", type=Path)
    for ad in ("--dizi-id", "--kitap", "--eser", "--yazar", "--lisans"):
        p.add_argument(ad, required=True)
    p.add_argument("--bolum-sayisi", type=int, default=3)
    p.add_argument("--format", default="short")
    p.add_argument("--butce-usd", type=float)
    p.add_argument("--azami-token", type=int)
    p.add_argument("--parca", type=int, default=8000)
    p = alt.add_parser("onay")
    p.add_argument("proje", type=Path)
    p.add_argument("ne", choices=["baslangic", "son", "bible"])
    p.add_argument("--bolum", type=int)
    p.add_argument("--not", dest="not_", default="")
    p.add_argument("--reddet", action="store_true", help="bible: öneriyi uygulamadan kapat")
    p = alt.add_parser("calistir")
    p.add_argument("proje", type=Path)
    p.add_argument("--bolum", type=int, required=True)
    p.add_argument("--animatik", action="store_true", help="klip yoksa kare/previz ile kurgula")
    p.add_argument("--previz", nargs="*", default=[], help="previz yapılacak sahneler (S01 S02 ...); verilmezse proje ayarı \"previz\" (varsayılan açık) tüm sahneleri seçer")
    p.add_argument("--juri2-cevap", type=Path, help="çevrimdışı test: hazır 2. jüri cevabı")
    p.add_argument("--dur", choices=["birlestir", "kare"], help="bu aşamadan sonra dur")
    p.add_argument("--juri1-atla", action="store_true", help="1. jüriyi çalıştırma (her klip için bir LLM çağrısı)")
    p = alt.add_parser("durum")
    p.add_argument("proje", type=Path)
    p = alt.add_parser("cozuldu")
    p.add_argument("proje", type=Path)
    p.add_argument("asama")
    p.add_argument("--atla", action="store_true", help="aşamayı yeniden koşma, atlandı say")
    a = ap.parse_args(argv)

    if a.komut == "yeni":
        a.proje.mkdir(parents=True, exist_ok=True)
        kitap = Path(a.kitap).resolve()
        yaz(a.proje / "proje.json", {"dizi_id": a.dizi_id, "kitap": str(kitap), "eser": a.eser, "yazar": a.yazar,
                                     "lisans": a.lisans, "bolum_sayisi": a.bolum_sayisi, "format": a.format,
                                     "butce_usd": a.butce_usd, "azami_token": a.azami_token, "parca": a.parca})
        w = Watcher(a.proje)
        w.ayarla("baslangic_onayi", "insan_bekliyor", neden="kitap + lisans onayı bekleniyor")
        print(f"Proje kuruldu: {a.proje}. Lisansı kontrol edip: python watcher.py onay {a.proje} baslangic")
        return 0
    w = Watcher(a.proje)
    if a.komut == "onay" and a.ne in ("son", "bible") and a.bolum is None:
        ap.error(f"onay {a.ne} için --bolum gerekli")
    if a.komut == "onay" and a.ne == "bible":
        return bible_onayla(w, a.bolum, a.not_, a.reddet)
    if a.komut == "onay":
        ad = "baslangic_onayi" if a.ne == "baslangic" else f"b{a.bolum:02d}.son_onayi"
        w.ayarla(ad, "tamam", onaylayan="insan", not_=a.not_, neden="")
        w.olay("insan_onayi", ne=ad, not_=a.not_)
        print(f"{ad} onaylandı")
        return 0
    if a.komut == "cozuldu":
        w.ayarla(a.asama, "atlandi" if a.atla else "bekliyor", neden="")
        w.olay("cozuldu", hedef=a.asama, atla=a.atla)
        print(f"{a.asama} -> {'atlandi' if a.atla else 'bekliyor'}")
        return 0
    if a.komut == "durum":
        print(w.ozet())
        return 0
    kod = bolum_calistir(w, a.bolum, a.animatik, a.previz, oku(a.juri2_cevap) if a.juri2_cevap else None,
                         a.dur, not a.juri1_atla)
    print("\n" + w.ozet())
    return kod


if __name__ == "__main__":
    sys.exit(main())
