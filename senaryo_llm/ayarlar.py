"""Proje ayarları (proje.json): tek liste, varsayılan, açıklama ve hangi modülü etkilediği.

Watcher açılışta `uygula(ayar)` çağırır; modül değişkenlerine dağıtım yalnızca burada yapılır.
`python watcher.py ayarlar <proje>` geçerli değerleri ve etkilerini, proje.json'daki bilinmeyen (yanlış yazılmış)
anahtarları gösterir.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

DIL_EN = ("The series language is ENGLISH. Write every dialogue line (replik), every action line (metin) and every "
          "on-screen summary in natural, modern English. This overrides any instruction in this prompt that asks for "
          "Turkish. JSON keys and enum values stay exactly as the schema defines them.")


@dataclass(frozen=True)
class Ayar:
    anahtar: str
    varsayilan: Any
    aciklama: str
    etki: tuple[str, ...] = ("watcher",)   # okuyan yer: "watcher" ya da "modul.DEGISKEN"
    uygula: Callable[[Any, dict], dict[str, Any]] | None = field(default=None, compare=False)
    """değer, tüm ayarlar -> {"modul.DEGISKEN": yeni değer}; None ise yalnızca watcher okur."""


def _negatif(ek, _):
    import storyboard
    import video_uret

    if not ek:
        return {}
    taban_s = getattr(storyboard, "_NEGATIF_TABAN", storyboard.NEGATIF)
    taban_v = getattr(video_uret, "_NEGATIF_TABAN", video_uret.NEGATIF)
    storyboard._NEGATIF_TABAN, video_uret._NEGATIF_TABAN = taban_s, taban_v  # iki kez uygulanırsa çift eklenmesin
    return {"storyboard.NEGATIF": f"{taban_s}, {ek}", "video_uret.NEGATIF": f"{taban_v}, {ek}"}


AYARLAR: list[Ayar] = [
    # kimlik ve kaynak
    Ayar("dizi_id", None, "dizi kimliği (dosya adlarında)"),
    Ayar("kitap", None, "kitap metni (.txt), proje klasörüne göre ya da mutlak"),
    Ayar("eser", None, "eserin adı (bible kaynak alanı)"),
    Ayar("yazar", None, "yazar (bible kaynak alanı)"),
    Ayar("lisans", None, "lisans notu; başlangıç onayında insan kontrol eder"),
    Ayar("bolum_sayisi", 3, "bible'ın kitabı böleceği bölüm sayısı"),
    Ayar("format", "short", "short (1,5–2 dk dikey) ya da bolum"),
    Ayar("parca", 8000, "kitap özetleme parça boyu (karakter)"),
    Ayar("kaynak_metin", True, "plan ve screenplay istemine bölümün kitap parçalarının ham metni eklensin mi"),
    # model ve bütçe
    Ayar("saglayici", "deepseek", "LLM sağlayıcısı (llm.SAGLAYICILAR)"),
    Ayar("butce_usd", None, "LLM + GPU toplam sınırı; aşılınca insana devreder (None: yalnızca kayıt)"),
    Ayar("azami_token", None, "toplam token sınırı"),
    Ayar("llm_fiyat", {"kimi": {"girdi": None, "cikti": None}, "deepseek": {"girdi": 0.3, "cikti": 1.2}},
         "1M token başına USD; bilinmiyorsa null"),
    Ayar("gpu_saat_usd", 0.59, "GPU saat ücreti (RunPod A40 secure, 2026-11)"),
    Ayar("comfy_url", None, "ComfyUI adresi; COMFY_URL ortam değişkeni önce gelir"),
    # akış
    Ayar("script2shot", True, "shot list'ten önce script2shot v5 aşaması (bNN.s2s); GPU pod'u gerektirir, kapatmak için false"),
    Ayar("s2s_iskelet", True, "çekim bölmeyi (sayı, sıra, kamera) tamamen v5 yapsın"),
    Ayar("previz", True, "her bölümde tüm sahnelerde Blender previz (2026-11-29 kullanıcı kararı)"),
    Ayar("sureklilik", True, "shot list kural katmanı (sureklilik.py): sahne başında kurulum planı, sert açıların yumuşatılması, sahneye giren karakterin geniş planda girişi, girmemiş karakterin kadrajdan çıkması"),
    Ayar("shot_duzeltme_turu", 3, "shot list doğrulaması geçmezse LLM'e hata listesiyle en çok kaç düzeltme turu verilsin"),
    Ayar("juri1_yeniden_uret", True, "jüri bir klibi reddedince klip jüri notuyla otomatik yeniden üretilsin (GPU harcar); kapalıysa insana devreder"),
    Ayar("juri2_azami_ret", 2, "2. jüri bu kadar ret sonra insana devreder"),
    # seslendirme (Piper, yerel, GPU'suz)
    Ayar("tts", False, "replik ve anlatıcı satırları yerel Piper TTS ile seslendirilsin (ses aşaması); varsayılan kapalı: LTX repliği kendisi söyler (video_replik_dili en)"),
    Ayar("video_replik_dili", "en", "multishot: replikler LTX'e İngilizce tırnak içinde verilir ve klip sesinde söylenir; altyazı Türkçe kalır (en | yok)"),
    Ayar("tts_sesleri", {}, "karakter_id | anlatici | cocuk | varsayilan -> {model: 'tr_TR-fahrettin-medium', perde: 1.0}"),
    Ayar("tts_model_klasoru", None, "Piper .onnx modellerinin klasörü (PIPER_MODELLERI ortam değişkeni de olur)"),
    Ayar("video_modu", "multishot", "multishot: ardışık 3-4 plan tek T2V klibi (kare aşaması yok, dikey 704x1280); tek: plan başına kare + I2V klip"),
    Ayar("multishot_boyut", None, "multishot klip boyutu [genişlik, yükseklik]; None: 704x1280 (9:16 dikey)"),
    Ayar("sahne_duzeni", True, "multishot: her sahne için sabit yerleşim tarifi (kim nerede, mesafe, nesneler, kamera tarafı) üretilir ve sahnenin her grubuna eklenir"),
    Ayar("derinlik", False, "multishot: bölüm klasöründeki previz_derinlik/<sahne>/derinlik karelerinden grup rehberi (Blender, derinlik.py) ve LTX Union Control IC-LoRA ile T2V"),
    Ayar("derinlik_gucu", 1.0, "derinlik rehberinin gücü (1,0; 0,6 neredeyse aynı çıktı)"),
    Ayar("juri_notlari_shot", True, "shot listesi yeniden üretilirken önceki 2. jüri notlarını (shot_list/video/kurgu sorunları ve puan önerileri) prompt'a ekle"),
    Ayar("multishot_ayni_kurulum", True, "multishot: yalnız aynı kurulumun planları (aynı kişiler, insert/kurulum planı değil) tek klipte toplanır; LTX farklı içerikli planları tek plana sıkıştırıyordu (Kaşağı b01: çok planlı 14 klibin 12'sinde planlanan kesme yok)",
         ("multishot.AYNI_KURULUM",), lambda v, _: {"multishot.AYNI_KURULUM": bool(v)}),
    Ayar("multishot_devam_gucu", 0.80, "multishot: son kareden devam eden klipte ilk karenin gücü (1 = kilitli, kesit yapmaz; düşük = kesebilir)"),
    Ayar("multishot_devam_kare", True, "multishot: aynı sahnenin sonraki grubu bir önceki grubun son karesinden (I2V) başlar; karakter yeri, mesafe ve nesneler taşınır"),
    Ayar("multishot_acilis_kare", True, "multishot: sahne başı ve sahneye yeni giren karakterin grubu, referans sayfalarından üretilen kareden başlar (acilis_kare.py)"),
    Ayar("multishot_acilis_gucu", 0.80, "multishot: referanslı açılış karesinin gücü (1 = kilitli)"),
    Ayar("karakter_lora", {}, "karakter_id -> LoRA dosyası ya da {dosya, guc, tetik}; burada olmayan karakter referans sayfasıyla üretilir (karakter_kimlik.py)"),
    Ayar("qwen_edit", {}, "Qwen-Image-Edit dosya adları/ayarları (karakter_kimlik.QWEN_EDIT üstüne yazılır)"),
    Ayar("qwen_image", {}, "Qwen-Image dosya adları/ayarları (kare_uret.QWEN üstüne yazılır; referans sayfaları)"),
    Ayar("klip_sesi", None, "klibin kendi sesi (0-1); None: seslendirme varsa 0 (LTX uydurma konuşma üretiyor), yoksa 1"),
    Ayar("tts_python", None, "Piper'ın kurulu olduğu Python (ayrı venv ise); PIPER_PYTHON ortam değişkeni de olur"),
    # içerik ve dil
    Ayar("icerik_kurallari", None, "her LLM sistem istemine eklenen bağlayıcı içerik kuralları",
         ("llm.ICERIK_KURALI",), lambda v, _: {"llm.ICERIK_KURALI": v or None}),
    Ayar("dil", "tr", "dizinin dili: tr ya da en (en: replikler İngilizce, LTX sesi üretir)",
         ("llm.DIL_KURALI", "video_uret.DIL"),
         lambda v, _: {"llm.DIL_KURALI": DIL_EN if v == "en" else None, "video_uret.DIL": v or "tr"}),
    Ayar("hedef_sure", None, "0: sahne/bölüm süre sınırı kapalı", ("dogrula.SURE_SINIRI",),
         lambda v, _: {"dogrula.SURE_SINIRI": v != 0}),
    # görüntü
    Ayar("video_prompt_eki", "", "her plan video istemine eklenen metin", ("shot_list.VIDEO_PROMPT_EKI",),
         lambda v, _: {"shot_list.VIDEO_PROMPT_EKI": v or ""}),
    Ayar("negatif_ek", None, "kare ve video negatif istemine eklenen metin",
         ("storyboard.NEGATIF", "video_uret.NEGATIF"), _negatif),
    Ayar("sahne_mekani", {}, "sahne kimliği -> mekân tarifi (bible mekânının yerine)", ("storyboard.SAHNE_MEKANI",),
         lambda v, _: {"storyboard.SAHNE_MEKANI": v or {}}),
    Ayar("kare_modeli", "ltx", "storyboard karesi: ltx ya da qwen", ("kare_uret.KARE_MODELI",),
         lambda v, _: {"kare_uret.KARE_MODELI": v or "ltx"}),
    Ayar("azami_klip_sn", 12, "tek LTX klibinin azami süresi; null = sınırsız", ("video_uret.AZAMI_KLIP_SN",),
         lambda v, _: {"video_uret.AZAMI_KLIP_SN": v}),
]
SOZLUK = {a.anahtar: a for a in AYARLAR}


def varsayilanlar() -> dict:
    import copy

    return {a.anahtar: copy.deepcopy(a.varsayilan) for a in AYARLAR}


def bilinmeyen(ayar: dict) -> list[str]:
    return sorted(k for k in ayar if k not in SOZLUK)


def uygula(ayar: dict) -> dict[str, Any]:
    """Modül değişkenlerini ayarlardan kurar; kurulanları {"modul.DEGISKEN": değer} olarak döndürür."""
    import importlib

    kurulan: dict[str, Any] = {}
    for a in AYARLAR:
        if a.uygula is None:
            continue
        deger = ayar.get(a.anahtar, a.varsayilan)
        for hedef, yeni in a.uygula(deger, ayar).items():
            modul, ad = hedef.split(".")
            setattr(importlib.import_module(modul), ad, yeni)
            kurulan[hedef] = yeni
    return kurulan


def rapor(ayar: dict) -> str:
    satirlar = []
    for a in AYARLAR:
        deger = ayar.get(a.anahtar, a.varsayilan)
        kaynak = "proje.json" if a.anahtar in ayar else "varsayılan"
        goster = str(deger).replace("\n", " ")
        satirlar.append(f"  {a.anahtar:18s} = {goster[:60]:60s} [{kaynak}] -> {', '.join(a.etki)}")
    yanlis = bilinmeyen(ayar)
    if yanlis:
        satirlar.append(f"  BİLİNMEYEN anahtar (yanlış yazılmış olabilir, etkisiz): {', '.join(yanlis)}")
    return "\n".join(satirlar)
