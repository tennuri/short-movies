"""Proje başına tek watcher süreci: işletim sistemi dosya kilidi.

Süreç ölünce (bilgisayar kapandı, terminal kapatıldı) kilit kendiliğinden düşer; bu yüzden kilit dosyası
"yarıda kalmış mı" sorusunun güvenilir cevabıdır. PID kontrolü kullanılmaz: Windows'ta os.kill(pid, 0)
süreci öldürür.
"""
from __future__ import annotations

import os
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt


def _kilitle(f) -> bool:
    try:
        if fcntl:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        return True
    except OSError:
        return False


def _ac(f) -> None:
    try:
        if fcntl:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        else:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass


class Kilit:
    def __init__(self, yol: Path):
        self.yol = Path(yol)
        self._f = None

    def al(self) -> bool:
        """True: kilit alındı (önceki sahip yok ya da ölmüş). False: canlı başka süreç tutuyor."""
        self.yol.parent.mkdir(parents=True, exist_ok=True)
        f = open(self.yol, "a+")
        if not _kilitle(f):
            f.close()
            return False
        f.seek(0)
        f.truncate()
        f.write(str(os.getpid()))
        f.flush()
        self._f = f
        return True

    def birak(self) -> None:
        if self._f:
            _ac(self._f)
            self._f.close()
            self._f = None

    @classmethod
    def canli_mi(cls, yol: Path) -> bool:
        """Başka bir süreç kilidi tutuyor mu? (kilit alınıp hemen bırakılırsa tutan yoktur)"""
        if not Path(yol).exists():
            return False
        k = cls(yol)
        if k.al():
            k.birak()
            return False
        return True
