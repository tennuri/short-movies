#!/bin/sh
# script2shot v5 çıkarımı, GPU pod'unda (H100 ya da 24 GB+ kart). Kitap zincirinin bNN.s2s aşaması için.
#
# Pod'a bu klasörü ve bölümün s2s_girdi.jsonl dosyasını yükleyin, sonra:
#   SCRIPT2SHOT_LORA=/workspace/egitim_v5/run/lora nohup sh pod_cikarim.sh s2s_girdi.jsonl s2s_cikti.jsonl &
# Sahne başına TEKRAR (varsayılan 3) deneme üretilir; köprü en az bozuk olanı seçer.
# Bitince log'da TUM_ISLER_BITTI görünür; s2s_cikti.jsonl'yi bölüm klasörüne indirip watcher'ı yeniden çalıştırın.
# Pod, iş bittikten DURDUR_SN saniye sonra kendini durdurur (varsayılan 900; 0 = durdurma).
#
# Dosya aktarımı için: python yukleme_sunucu.py <token> <klasör> 8000
# LoRA ağırlıkları repoda değildir (lora_v5.tgz, eğitim pod'unda ya da yerelde model/v5/).
set -u
GIRDI=${1:?girdi .jsonl}
CIKTI=${2:?cikti .jsonl}
DURDUR_SN=${DURDUR_SN:-900}
cd "$(dirname "$0")"

pip install unsloth==2026.11.12 > pip.log 2>&1
# 2026-11-30 A40 (torch 2.14.1/cu130): unsloth'un getirdiği mslk .so yüklenemiyor (OSError), çıkarım Traceback ile düşüyor
pip uninstall -y mslk >> pip.log 2>&1 || true
HF_HOME=${HF_HOME:-/workspace/hf} python cikar_v3.py --girdi "$GIRDI" --cikti "$CIKTI" \
    --tekrar "${TEKRAR:-3}" --cekim-sayisi oto > cikarim.log 2>&1
echo TUM_ISLER_BITTI >> cikarim.log

if [ "$DURDUR_SN" -gt 0 ] && [ -n "${RUNPOD_POD_ID:-}" ]; then
    sleep "$DURDUR_SN"
    runpodctl stop pod "$RUNPOD_POD_ID"
fi
