"""Genel watcher: boru hattını aşama aşama çalıştırır, durumu, günlüğü, bütçeyi, kadroyu ve türü izler,
çözemediği durumu insana devreder (eskalasyon).

Proje klasörü:
    <proje>/proje.json        ayarlar (dizi, kitap, bütçe, fiyatlar)
    <proje>/durum.json        her aşamanın durumu (bekliyor/tamam/hata/dis_bekliyor/insan_bekliyor/atlandi)
    <proje>/olaylar.jsonl     her olay bir satır (aşama başı/sonu, LLM çağrısı, maliyet, eskalasyon)
    <proje>/kadro.json        karakter kaydı: ilk görünüm (isim baloncuğu için), LoRA ve ses durumu
    <proje>/eskalasyon.md     insanın bakması gerekenler
    <proje>/bible.json, <proje>/b01/...   aşama çıktıları

Varsayılan açık (proje.json "script2shot": false ile kapanır): shot list LLM'inden önce b<NN>.s2s aşaması çalışır;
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

import ayarlar
import sureklilik
from kilit import Kilit

KLASOR = Path(__file__).parent
DURUMLAR = ("bekliyor", "calisiyor", "tamam", "hata", "dis_bekliyor", "insan_bekliyor", "atlandi", "yeniden")
VARSAYILAN_AYAR = ayarlar.varsayilanlar()  # anahtarların tam listesi, açıklamaları ve etkileri: ayarlar.py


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
        self.proje_ayar = oku(proje / "proje.json", {})
        self.ayar = {**ayarlar.varsayilanlar(), **self.proje_ayar}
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

    # ---------------------------------------------------------------- kesintiye dayanıklılık
    def kilit_al(self) -> bool:
        """Aynı projede ikinci watcher başlamasın. Dosya kilidi süreç ölünce düştüğü için kilit alınabiliyorsa
        önceki koşu bitmiş ya da yarıda kalmıştır."""
        self._kilit = Kilit(self.proje / ".watcher.kilit")
        return self._kilit.al()

    def kilit_birak(self) -> None:
        if getattr(self, "_kilit", None):
            self._kilit.birak()

    def yarida_kalanlari_sifirla(self) -> list[str]:
        """Kilit bizdeyken "calisiyor" görünen her aşama önceki süreçten kalmıştır: "yeniden" yapılır, elle
        `cozuldu` gerekmez (In His Shadows b01.video, 2026-11-30)."""
        kalan = [ad for ad, a in self.durum["asamalar"].items() if a["durum"] == "calisiyor"]
        for ad in kalan:
            self.ayarla(ad, "yeniden", neden="önceki koşu yarıda kalmıştı (süreç yok), baştan başlıyor")
            self.olay("yarida_kalan", asama=ad)
        return kalan

    # ---------------------------------------------------------------- eskalasyon
    def eskale(self, neden: str, baglam: dict | None = None) -> None:
        ad = self._etkin or "genel"
        with open(self.proje / "eskalasyon.md", "a", encoding="utf-8") as f:
            f.write(f"\n## {simdi()} — {ad}\n\n{neden}\n")
            if baglam:
                f.write("\n```json\n" + json.dumps(baglam, ensure_ascii=False, indent=1)[:4000] + "\n```\n")
            f.write(f"\nÇözünce: `python watcher.py cozuldu {self.proje} {ad}`\n")
        self.olay("eskalasyon", neden=neden)
        if self._etkin:
            self.ayarla(self._etkin, "insan_bekliyor", neden=neden)
        raise Eskalasyon(neden)

    # ---------------------------------------------------------------- aşama çalıştırıcı
    def _icerik_kurallarini_uygula(self) -> None:
        """proje.json'dan modül değişkenlerine giden ayarlar (içerik kuralları, dil, negatif istem, kare modeli ...)
        yalnızca ayarlar.uygula'da dağıtılır; liste ve etkileri: `python watcher.py ayarlar <proje>`."""
        ayarlar.uygula(self.ayar)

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
        canli = Kilit.canli_mi(self.proje / ".watcher.kilit")
        for ad, a in self.durum["asamalar"].items():
            ek = a.get("neden") or ""
            if a["durum"] == "calisiyor" and not canli:
                a = {**a, "neden": "süreç yok, yarıda kalmış (calistir yeniden başlatır)"}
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
    """Varsayılan açık (proje.json "script2shot": false kapatır): eğitilmiş shot list modeli v5'ten kamera önerisi.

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
                f"script2shot v5 çıktısı bekleniyor: {k / 's2s_girdi.jsonl'} dosyasını repodaki script2shot/ "
                "klasörüyle birlikte GPU pod'una yükleyip 'sh pod_cikarim.sh s2s_girdi.jsonl s2s_cikti.jsonl' "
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


def juri_shot_notlari(k: Path) -> dict[str, list[str]]:
    """Önceki 2. jürinin shot_list/video/kurgu aşamasındaki sorun ve önerileri, sahne bazında (eski bolum_shots.json
    numaralarıyla). Yeniden üretimde shot listesi aynı hataları tekrarlamasın diye prompt'a girer."""
    adaylar = [p for p in list(k.glob("juri2.json")) + list(k.glob("juri2_t*.json"))]
    shots_yolu = k / "bolum_shots.json"
    if not adaylar or not shots_yolu.exists():
        return {}
    juri = oku(max(adaylar, key=lambda p: p.stat().st_mtime))
    sahne_of = {sh["shot"]: sh["scene"] for sh in oku(shots_yolu).get("shots", [])}
    notlar: dict[str, list[str]] = {}
    for sorun in juri.get("sorunlar", []):
        if sorun.get("ciddiyet") == "dusuk" or sorun.get("kaynak") == "kural":
            continue
        metin = f"plan {sorun.get('shots')}: {sorun.get('sorun', '')} Öneri: {sorun.get('oneri', '')}".strip()
        for sid in sorted({sahne_of[no] for no in sorun.get("shots", []) if no in sahne_of}):
            notlar.setdefault(sid, []).append(metin)
    for k_, v in (juri.get("puan_onerileri") or {}).items():
        notlar.setdefault("*", []).append(f"{k_}: {v}")
    return notlar


def asama_shot(w: Watcher, plan: dict, sahneler: dict, tur: dict, n: int,
               oneriler: dict[str, str] | None = None) -> dict:
    import shot_list
    from llm import sor_json

    k = bolum_klasoru(w, n)
    bloklar = []
    oneriler = oneriler or {}
    juri_notlari = juri_shot_notlari(k) if w.ayar.get("juri_notlari_shot", True) else {}
    adlar = sureklilik.adlar_bible(oku(w.proje / "bible.json"))
    onceki_sahne = None
    for ps in plan["sahneler"]:
        sid = ps["sahne_id"]
        hedef = k / f"shots_{sid}.json"

        def is_(sid=sid, hedef=hedef, onceki_sahne=onceki_sahne):
            if not hedef.exists():
                # v5 iskeleti (proje "s2s_iskelet", varsayılan açık): çekim bölmeyi tamamen v5 yapar
                yapi = (oku(k / "s2s_oneri.json") or {}).get("yapi", {}).get(sid) if w.ayar.get("s2s_iskelet", True) else None
                iskelet = shot_list.iskelet_duz(yapi, sahneler[sid]) if yapi else None
                kurulum = bool(w.ayar.get("sureklilik", True)) and sureklilik.kurulum_gerekli(sahneler[sid], onceki_sahne)
                if kurulum and iskelet and iskelet[0]["size"] not in sureklilik.GENIS:  # LLM kurulum planını görsün
                    iskelet[0] = dict(iskelet[0], size="wide shot", angle="eye level")
                m = shot_list.prompt_olustur(sahneler[sid], tur, kamera_onerisi=oneriler.get(sid), iskelet=iskelet,
                                             kurulum=kurulum,
                                             onceki_plan=bloklar[-1]['shots'][-1] if bloklar and bloklar[-1].get('shots') else None,
                                             juri_notlari=(juri_notlari.get(sid, []) + juri_notlari.get('*', [])) or None)
                def sabitle(c, s=sahneler[sid]):  # scene/location sahneden belli; LLM'in biçim hatası
                    for sh in c.get("shots", []):     # (In His Shadows: 'IC_mekan_kulup') zinciri durdurmasın
                        sh["scene"], sh["location"] = s["sahne_id"], s["baslik_satiri"]["mekan_id"]
                    c = shot_list.ingilizce_nesne(c)
                    c = shot_list.iskeleti_uygula(c, iskelet, s) if iskelet else c
                    if w.ayar.get("sureklilik", True):  # kurulum planı, açı disiplini, giriş planı (sureklilik.py)
                        sureklilik.uygula(c, s, onceki_sahne)
                    return c

                cevap, _ = sor_json(m["system"], m["user"], w.ayar["saglayici"])
                hatalar, _ = shot_list.dogrula_shot(sabitle(cevap), sahneler[sid], iskelet=iskelet)
                for _tur in range(int(w.ayar.get("shot_duzeltme_turu", 3))):  # tek tur yetmiyordu (In His Shadows S02)
                    if not hatalar:
                        break
                    cevap, _ = sor_json(m["system"], m["user"] + "\n\nÖnceki cevabın hataları (düzelt):\n- "
                                        + "\n- ".join(hatalar) + "\n\nÖnceki cevap:\n" + json.dumps(cevap, ensure_ascii=False),
                                        w.ayar["saglayici"])
                    hatalar, _ = shot_list.dogrula_shot(sabitle(cevap), sahneler[sid], iskelet=iskelet)
                if hatalar:
                    w.eskale(f"{sid} shot listesi doğrulamadan geçmedi", {"hatalar": hatalar})
                yaz(hedef, shot_list.video_hazirla(cevap, tur, sahneler[sid], adlar))
            return {"plan": len(oku(hedef)["shots"])}

        w.calistir(f"b{n:02d}.shot.{sid}", is_)
        bloklar.append(oku(hedef))
        onceki_sahne = sahneler[sid]

    def birlestir():
        bolum = shot_list.birlestir(plan, bloklar)
        yaz(k / "bolum_shots.json", bolum)
        ilkler = w.kadro_bolum(n, bolum)
        etiketsiz = {c["id"] for c in oku(w.proje / "bible.json").get("characters", [])
                     if c.get("isim_etiketi") is False}
        ilkler = [dict(x, ad=re.sub(r"\s*\(.*?\)", "", x["ad"]).strip()) for x in ilkler
                  if x["karakter_id"] not in etiketsiz]
        yaz(k / "isim_baloncuklari.json", ilkler)  # 9 · Ses ve grafik aşaması okuyacak
        import video_uret
        uzun = [s["shot"] for s in bolum["shots"] if video_uret.klip_suresi(s) < s["duration_s"]]
        if uzun:  # GPU'dan önce görünsün: bu planların klibi kısa kalacak, kurgu son kareyi donduracak
            w.olay("uzun_plan", shots=uzun, azami_klip_sn=video_uret.AZAMI_KLIP_SN)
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


def kimlik_kur(w: Watcher) -> None:
    """Karakter kimliği: proje.json "karakter_lora"daki karakterler LoRA ile, diğerleri referans sayfasıyla."""
    import karakter_kimlik as kk

    kk.LORA = kk.lora_haritasi(w.ayar, oku(w.proje / "lora_blueprint.json", {}))
    kk.REFERANS_KLASORU = w.proje / "referanslar"
    kk.QWEN_EDIT.update(w.ayar.get("qwen_edit") or {})
    import kare_uret

    kare_uret.QWEN.update(w.ayar.get("qwen_image") or {})
    degisti = False
    for kid, k in w.kadro.items():
        durum = f"egitildi:{kk.LORA[kid]['dosya']}" if kid in kk.LORA else k.get("lora")
        if kid not in kk.LORA and str(durum).startswith("egitildi:"):  # LoRA proje.json'dan çıkarıldı
            durum = "yok"
        if durum != k.get("lora"):
            k["lora"], degisti = durum, True
        ref = kk.referans_yolu(kid)
        if k.get("referans") != (ref.name if ref else None):
            k["referans"], degisti = (ref.name if ref else None), True
    if degisti:
        w.kaydet()


def asama_referans(w: Watcher, bolum: dict, bible: dict, n: int) -> None:
    """Bölümde görünen ve LoRA'sı olmayan karakterlere referans sayfası (bir kez; var olan üstüne yazılmaz)."""
    import karakter_kimlik as kk

    kimlik_kur(w)
    gorunen = sorted({kid for s in bolum["shots"] for kid in s.get("characters", [])})
    eksik = [kid for kid in gorunen if kk.kip(kid) == "yok"]

    def is_():
        if not eksik:
            return {"lora": sum(kk.kip(k) == "lora" for k in gorunen), "yeni": 0}
        url = os.environ.get("COMFY_URL") or w.ayar.get("comfy_url")
        if not url:
            raise DisBekliyor("COMFY_URL yok: referans sayfaları için ComfyUI (Qwen-Image) pod'u gerekli")
        t = time.time()
        r = kk.referanslari_uret(bible, eksik, url)
        w.gpu_kaydi(time.time() - t, f"referans sayfaları ({len(eksik)})")
        hatali = [kid for kid in eksik if str(r["karakterler"].get(kid, {}).get("durum", "")).startswith("hata")]
        if hatali:
            raise RuntimeError(f"referans üretilemeyen karakterler: {hatali}")
        kimlik_kur(w)
        return {"lora": sum(kk.kip(k) == "lora" for k in gorunen), "yeni": len(eksik)}

    # Yeni karakter ya da silinen referans aşamayı yeniden açar
    if eksik and w.asama(f"b{n:02d}.referans")["durum"] == "tamam":
        w.ayarla(f"b{n:02d}.referans", "bekliyor")
    w.calistir(f"b{n:02d}.referans", is_, yeniden_dene=0)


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


def klipleri_yeniden_uret(w: Watcher, n: int, notlar: dict[int, str], kaynak: str) -> list[int]:
    """Jürinin reddettiği klipleri yeniden üretime hazırlar: eski klip klipler/eski'ye taşınır (kurgu orayı görmez),
    jüri notu bir sonraki üretimin prompt'una girer, tohum değişir; video, 1. jüri ve kurgu aşamaları yeniden açılır.
    Eskiden video_uret var olan klibi atlıyor, jüri notu hiçbir yere girmiyordu."""
    k = bolum_klasoru(w, n)
    klipler, eski = k / "klipler", k / "klipler" / "eski"
    kayit = oku(k / "yeniden_uretim.json", {"notlar": {}, "tur": {}})
    for no, metin in sorted(notlar.items()):
        eski.mkdir(parents=True, exist_ok=True)
        kayit["tur"][str(no)] = kayit["tur"].get(str(no), 0) + 1
        for f in list(klipler.glob(f"shot_{no:02d}.mp4")) + list(klipler.glob(f"shot_{no:02d}_*.mp4")):
            os.replace(f, eski / f"{f.stem}_t{kayit['tur'][str(no)]}{f.suffix}")
        kayit["notlar"][str(no)] = metin
        w.ayarla(f"b{n:02d}.juri1.shot{no:02d}", "yeniden", neden=f"yeniden üretildi ({kaynak})")
        w.olay("klip_yeniden_uretim", shot=no, sira=kayit["tur"][str(no)], kaynak=kaynak, not_=metin[:300])
    yaz(k / "yeniden_uretim.json", kayit)
    w.ayarla(f"b{n:02d}.video", "yeniden", neden=f"{len(notlar)} klip yeniden üretilecek ({kaynak})")
    if w.asama(f"b{n:02d}.kurgu")["durum"] == "tamam":
        w.ayarla(f"b{n:02d}.kurgu", "yeniden", neden="klipler değişti")
    return sorted(notlar)


def asama_video(w: Watcher, bolum: dict, n: int, animatik: bool, sinir: int | None = None) -> list[int]:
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
            yu = oku(k / "yeniden_uretim.json", {"notlar": {}, "tur": {}})
            r = video_uret.uret(bolum, oku(w.proje / "bible.json"), klipler, k / "kareler", url,
                                numaralar=eksik[:sinir] if sinir else eksik,  # deneme: yalnızca ilk N eksik klip
                                duzeltme={int(a): v for a, v in yu["notlar"].items()},
                                tur={int(a): v for a, v in yu["tur"].items()})
            w.gpu_kaydi(time.time() - t, f"video klipleri ({len(eksik)})")
            kirpilan = {n: x["kirpildi"] for n, x in r["klipler"].items() if x.get("kirpildi")}
            if kirpilan:
                w.olay("klip_kirpildi", shots=kirpilan)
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


def multishot_gruplari(w: Watcher, bolum: dict, bible: dict, n: int) -> tuple[list[dict], dict, dict]:
    """Bölümün multishot grupları + replik çevirisi + sahne düzeni (çeviri ve düzen dosyada önbellekli)."""
    import multishot

    k = bolum_klasoru(w, n)
    ceviri = {}
    if w.ayar.get("video_replik_dili", "en") == "en":  # LTX repliği İngilizce söyler, altyazı Türkçe kalır
        import ceviri as ceviri_modulu

        ceviri = ceviri_modulu.uret(bolum, k / "replik_en.json", w.ayar["saglayici"])
    duzen = {}
    if w.ayar.get("sahne_duzeni", True):  # sahne başına sabit yerleşim tarifi: konuşma planları arasında mesafe tutsun
        import sahne_duzeni

        sahneler = {sid: oku(k / f"sahne_{sid}.json") for sid in sorted({s["scene"] for s in bolum["shots"]})}
        duzen = sahne_duzeni.uret_gruplar(bolum, {a: b for a, b in sahneler.items() if b}, bible,
                                          k / "sahne_duzeni_grup.json", w.ayar["saglayici"])
    gruplar = multishot.olustur(bolum, bible, None, ceviri, duzen)
    return gruplar, ceviri, duzen


def asama_acilis(w: Watcher, bolum: dict, bible: dict, n: int) -> None:
    """Multishot: referanslı açılış kareleri (acilis_kare.py). proje.json "multishot_acilis_kare": false kapatır."""
    import acilis_kare

    if not w.ayar.get("multishot_acilis_kare", True):
        return
    cikti = bolum_klasoru(w, n) / "acilis"
    gruplar, _, duzen = multishot_gruplari(w, bolum, bible, n)
    gerek = acilis_kare.acilis_gruplari(gruplar, bible)
    eksik = [no for no in gerek if not (cikti / f"grup_{no:02d}.png").exists()]

    def is_():
        if not eksik:
            return {"acilis": len(gerek), "yeni": 0}
        url = os.environ.get("COMFY_URL") or w.ayar.get("comfy_url")
        if not url:
            raise DisBekliyor("COMFY_URL yok: açılış kareleri için ComfyUI (Qwen-Image-Edit) pod'u gerekli")
        t = time.time()
        r = acilis_kare.uret(gruplar, bible, cikti, url, duzen=duzen)
        w.gpu_kaydi(time.time() - t, f"açılış kareleri ({len(eksik)})")
        hatali = {no: r[str(no)]["durum"] for no in eksik if r[str(no)]["durum"].startswith("hata")}
        if hatali:
            raise RuntimeError(f"açılış karesi üretilemeyen gruplar: {hatali}")
        return {"acilis": len(gerek), "yeni": len(eksik)}

    if eksik and w.asama(f"b{n:02d}.acilis")["durum"] == "tamam":  # silinen kare aşamayı yeniden açar
        w.ayarla(f"b{n:02d}.acilis", "bekliyor")
    w.calistir(f"b{n:02d}.acilis", is_, yeniden_dene=0)


def asama_video_multishot(w: Watcher, bolum: dict, bible: dict, n: int, animatik: bool, sinir: int | None = None) -> int:
    """Multishot T2V: ardışık planlar tek klipte (grup_NN.mp4). Dönen: eksik grup sayısı."""
    k = bolum_klasoru(w, n)
    klipler = k / "klipler"
    gruplar, ceviri, duzen = multishot_gruplari(w, bolum, bible, n)
    url = os.environ.get("COMFY_URL") or w.ayar.get("comfy_url")

    def eksik_gruplar():
        return [g["grup"] for g in gruplar if not (klipler / f"grup_{g['grup']:02d}.mp4").exists()]

    def is_():
        eksik = eksik_gruplar()
        if eksik and url:
            import video_uret

            t = time.time()
            b = w.ayar.get("multishot_boyut")
            video_uret.uret_multishot(bolum, bible, klipler, url, azami_grup=sinir,
                                      boyut=tuple(b) if b else None, ceviri=ceviri, duzen=duzen,
                                      acilis=(k / "acilis") if w.ayar.get("multishot_acilis_kare", True) else None,
                                      acilis_gucu=float(w.ayar.get("multishot_acilis_gucu", 0.80)),
                                      devam_kare=w.ayar.get("multishot_devam_kare", True),
                                      devam_gucu=float(w.ayar.get("multishot_devam_gucu", 0.80)),
                                      derinlik_kok=(k / "previz_derinlik") if w.ayar.get("derinlik", False) else None,
                                      derinlik_gucu=float(w.ayar.get("derinlik_gucu", 1.0)))
            w.gpu_kaydi(time.time() - t, f"multishot klipleri ({len(eksik)} grup)")
            eksik = eksik_gruplar()
        if eksik and not animatik and not sinir:
            raise DisBekliyor(f"{len(eksik)} multishot grubu için klip yok ({klipler}): {eksik}")
        return {"grup": len(gruplar), "eksik": eksik}

    # Sınırlı (deneme) koşu asıl aşamayı "tamam" işaretlemesin: tam koşu eksik grupları sürdürebilsin
    w.calistir(f"b{n:02d}.video" + ("_deneme" if sinir else ""), is_, yeniden_dene=0)
    return len(eksik_gruplar())


def asama_juri1(w: Watcher, bolum: dict, bible: dict, tur: dict, n: int) -> dict[int, str]:
    """Yeniden üretilmesi gereken {shot: jüri notu}; boşsa tüm klipler geçti."""
    import juri1
    from kurgu import kaynak_bul

    k = bolum_klasoru(w, n)
    klipler = k / "klipler"
    yeniden: dict[int, str] = {}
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
                return {"puan": r["agirlikli_puan"], "yeniden": r["geri_bildirim"]}
            return {"puan": r["agirlikli_puan"]}

        sonuc = w.calistir(ad, is_, yeniden_dene=0)
        if sonuc and sonuc.get("yeniden"):
            yeniden[s["shot"]] = sonuc["yeniden"]
    return yeniden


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
            # shot_list/senaryo notları artık sessizce kaybolmaz: bunlar GPU'suz kurguyla ya da klip yeniden üretimiyle
            # düzelmez, aynı kliplerle tekrar jüriye girmek Kaşağı'daki gibi 5 ret döngüsüne yol açar.
            yukari = {a: v for a, v in r["yeniden"].items() if a in ("shot_list", "senaryo")}
            if yukari and not any(a in ("video", "kurgu") for a in r["yeniden"]):
                w.eskale("2. jüri notları yalnızca shot list/senaryo düzeltmesi istiyor; klip ya da kurgu değişikliği "
                         "yetmez", dict(baglam, yukari_asamalar=yukari))
            klipler = {}
            for sorun in r.get("sorunlar", []):
                if sorun.get("asama") == "video":
                    for no in sorun.get("shots", []):
                        klipler[no] = (klipler.get(no, "") + " " + f"{sorun.get('sorun', '')} {sorun.get('oneri', '')}").strip()
            if klipler and w.ayar.get("juri1_yeniden_uret", True):
                klipleri_yeniden_uret(w, n, klipler, "2. jüri")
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
    if a["durum"] == "tamam" and w.ayar.get("tts", False) and not (k / "tts_plani.json").exists():
        w.ayarla(ad, "yeniden", neden="Türkçe seslendirme (TTS) henüz üretilmedi")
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
        tts = {"konusma": [], "eksik": [], "uyarilar": []}
        if w.ayar.get("tts", False):  # yerel Piper, CPU; GPU gerekmez
            import seslendirme

            if w.ayar.get("tts_python"):
                os.environ["PIPER_PYTHON"] = str(w.ayar["tts_python"])
            tts = seslendirme.uret(seslendirme.satirlari_cikar(rapor, bolum["shots"], oku(w.proje / "bible.json")),
                                   k / "ses", w.ayar.get("tts_sesleri") or {},
                                   Path(w.ayar["tts_model_klasoru"]) if w.ayar.get("tts_model_klasoru") else None)
            yaz(k / "tts_plani.json", tts)
            for u in tts["uyarilar"]:
                w.olay("tts_uyari", mesaj=u)
        return {"muzik": len(plan["muzik"]), "sfx": len(plan["sfx"]), "eksik": len(eksik),
                "tts": len(tts["konusma"]), "tts_eksik": len(tts["eksik"])}

    w.calistir(ad, is_)


def klip_sesi_seviyesi(w: Watcher, k: Path) -> float:
    """Klibin kendi sesi: Türkçe seslendirme (TTS) varsa LTX'in uydurma konuşması tamamen kapatılır (ayar klip_sesi ile
    değiştirilir); yoksa 1.0."""
    ayar = w.ayar.get("klip_sesi")
    if ayar is not None:
        return float(ayar)
    return 0.0 if w.ayar.get("tts", False) and (oku(k / "tts_plani.json") or {}).get("konusma") else 1.0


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
                         oku(k / "muzik_plani.json"), k / "ses", bolum["shots"],
                         ((oku(k / "tts_plani.json") or {}).get("konusma") if w.ayar.get("tts", False) else None),
                         klip_sesi_seviyesi(w, k))
        return {"baloncuk": len(r["baloncuklar"]), "muzik": r["muzik_girisi"], "sfx": r["sfx"], "uyari": len(r["uyarilar"])}

    w.calistir(ad, is_)
    return son


def bolum_calistir(w: Watcher, n: int, animatik: bool = False, previz_sahneleri: list[str] | None = None,
                   juri2_cevap: dict | None = None, dur: str | None = None, juri1: bool = True,
                   klip_sinir: int | None = None) -> int:
    if w.asama("baslangic_onayi")["durum"] != "tamam":
        print("Başlangıç onayı yok: önce `watcher.py onay <proje> baslangic` (kitap ve lisans insan kontrolünden geçmeli).")
        w.ayarla("baslangic_onayi", "insan_bekliyor", neden="kitap + lisans onayı bekleniyor")
        return 3
    if not w.kilit_al():
        print(f"Başka bir watcher bu projede çalışıyor ({w.proje / '.watcher.kilit'}); ikinci süreç başlatılmadı.")
        return 6
    kalan = w.yarida_kalanlari_sifirla()
    if kalan:
        print(f"Yarıda kalan aşamalar yeniden başlatılıyor: {', '.join(kalan)}")
    w.llm_baglan()
    yanlis = ayarlar.bilinmeyen(w.proje_ayar)
    if yanlis:  # yanlış yazılmış anahtar sessizce etkisiz kalmasın
        print(f"UYARI: proje.json'da bilinmeyen anahtar (etkisiz): {', '.join(yanlis)}  (bkz. watcher.py ayarlar)")
        w.olay("bilinmeyen_ayar", anahtarlar=yanlis)
    try:
        bible = asama_bible(w)
        asama_lora_blueprint(w, bible)
        plan = asama_plan(w, bible, n)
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
        multishot_modu = w.ayar.get("video_modu", "multishot") == "multishot"
        try:
            asama_referans(w, bolum, bible, n)
            if multishot_modu:  # plan başına kare yok; yalnızca referanslı açılış kareleri
                asama_acilis(w, bolum, bible, n)
            else:
                asama_kare(w, bolum, bible, tur, n)
        except DisBekliyor:
            if not animatik:
                raise
        kimlik_kur(w)  # animatikte referans/kare atlanmış olabilir: video LoRA'ları yine kurulsun
        if dur == "kare":
            print(f"Bölüm {n}: kare aşamasında durduruldu (--dur kare)")
            return 0
        if dur == "video":  # deneme: ilk N klibi (multishot: N grup) üret ve dur (kurgu/jüri/ses yok)
            if multishot_modu:
                asama_video_multishot(w, bolum, bible, n, True, klip_sinir)
            else:
                asama_video(w, bolum, n, True, klip_sinir)
            print(f"Bölüm {n}: ilk {klip_sinir or 'tüm'} klip üretildi, durduruldu (--dur video)")
            return 0
        import juri1 as juri1_modulu

        if multishot_modu:  # 1. jüri plan başına klip bekler; multishot'ta tek üretim, jüri 2 değerlendirir
            asama_video_multishot(w, bolum, bible, n, animatik)
            juri1 = False
        for tur_no in range(1, 1 if multishot_modu else juri1_modulu.AZAMI_DENEME + 1):
            if not multishot_modu:
                asama_video(w, bolum, n, animatik)
            yeniden = asama_juri1(w, bolum, bible, tur, n) if juri1 else {}
            if not yeniden:
                break
            if not w.ayar.get("juri1_yeniden_uret", True):
                raise DisBekliyor(f"1. jüri yeniden üretim istedi: {yeniden} (juri1_yeniden_uret kapalı)")
            if tur_no == juri1_modulu.AZAMI_DENEME:  # juri1.karar bu noktada zaten "insana" verir; yine de sınırı koru
                w.eskale(f"1. jüri {tur_no} turda geçmedi: {sorted(yeniden)}")
            klipleri_yeniden_uret(w, n, yeniden, "1. jüri")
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
        w.kilit_birak()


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
    p.add_argument("ne", choices=["baslangic", "son"])
    p.add_argument("--bolum", type=int)
    p.add_argument("--not", dest="not_", default="")
    p = alt.add_parser("calistir")
    p.add_argument("proje", type=Path)
    p.add_argument("--bolum", type=int, required=True)
    p.add_argument("--animatik", action="store_true", help="klip yoksa kare/previz ile kurgula")
    p.add_argument("--previz", nargs="*", default=[], help="previz yapılacak sahneler (S01 S02 ...); verilmezse proje ayarı \"previz\" (varsayılan açık) tüm sahneleri seçer")
    p.add_argument("--juri2-cevap", type=Path, help="çevrimdışı test: hazır 2. jüri cevabı")
    p.add_argument("--dur", choices=["birlestir", "kare", "video"], help="bu aşamadan sonra dur")
    p.add_argument("--klip-sayisi", type=int, help="--dur video ile: yalnızca ilk N eksik klip üretilir (deneme)")
    p.add_argument("--juri1-atla", action="store_true", help="1. jüriyi çalıştırma (her klip için bir LLM çağrısı)")
    p = alt.add_parser("durum")
    p.add_argument("proje", type=Path)
    p = alt.add_parser("ayarlar", help="proje ayarlarının geçerli değerleri, kaynakları ve etkiledikleri yer")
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
    if not (a.proje / "proje.json").exists():  # "durum in_his_shadows" gibi yanlış yol sessizce boş proje kurmasın
        print(f"{a.proje} bir proje klasörü değil (proje.json yok); proje adı değil yolu verin, ör. diziler/<ad>")
        return 2
    w = Watcher(a.proje)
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
    if a.komut == "ayarlar":
        print(ayarlar.rapor(w.proje_ayar))
        return 0
    kod = bolum_calistir(w, a.bolum, a.animatik, a.previz, oku(a.juri2_cevap) if a.juri2_cevap else None,
                         a.dur, not a.juri1_atla, a.klip_sayisi)
    print("\n" + w.ozet())
    return kod


if __name__ == "__main__":
    sys.exit(main())
