"""Keep speech recognition from exhausting the computer's memory.

A Whisper model needs 1-4 GB. When that does not fit, the kernel kills whatever it likes -
the browser, the terminal, the desktop. So the worker (1) checks before loading, (2) waits
for memory to become free, and (3) volunteers to be the first process to be killed.
"""
from __future__ import annotations

import ctypes
import gc
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Callable

# Measured with faster-whisper (CPU and CUDA): peak while loading ~ model file + 450 MB;
# the rest covers one block of audio (engine.BLOCK_SECONDS) and the spectrogram made from it.
MODEL_OVERHEAD = 800 * 1024 * 1024
WAIT_SECONDS = 90.0
# On the card the model is held as int8: large-v3 (3.1 GB file) was measured at about 2.4 GB in use.
CARD_MODEL_SHARE = 0.55
CARD_OVERHEAD = 750 * 1024 * 1024
CARD_WAIT_SECONDS = 600.0
MEMINFO = Path('/proc/meminfo')


class NotEnoughMemory(MemoryError):
    """User-facing (Turkish) explanation."""


def _windows_available() -> int | None:
    class Status(ctypes.Structure):
        _fields_ = [('length', ctypes.c_uint32), ('load', ctypes.c_uint32)] + [
            (name, ctypes.c_uint64) for name in ('total', 'available', 'page_total', 'page_available',
                                                 'virtual_total', 'virtual_available', 'extended')]
    status = Status(length=ctypes.sizeof(Status))
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
        return None
    return int(status.available)


def mac_available(text: str) -> int | None:
    """Free + inactive + purgeable + speculative pages from ``vm_stat``."""
    size = re.search(r'page size of (\d+) bytes', text)
    pages = {name: int(count) for name, count in re.findall(r'^Pages ([a-z ]+):\s+(\d+)\.', text, re.M)}
    if not size or 'free' not in pages:
        return None
    return int(size.group(1)) * sum(pages.get(name, 0) for name in ('free', 'inactive', 'purgeable', 'speculative'))


def available_bytes() -> int | None:
    """Memory that can be used without swapping; ``None`` where it cannot be read."""
    try:
        if os.name == 'nt':
            return _windows_available()
        if sys.platform == 'darwin':
            return mac_available(subprocess.run(['/usr/bin/vm_stat'], capture_output=True, text=True, timeout=5).stdout)
    except (OSError, AttributeError, subprocess.SubprocessError):
        return None
    try:
        for line in MEMINFO.read_text().splitlines():
            if line.startswith('MemAvailable:'):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def give_back() -> None:
    """Return freed memory to the system after a long list (glibc keeps it otherwise)."""
    gc.collect()
    if sys.platform.startswith('linux'):
        try:
            ctypes.CDLL(None).malloc_trim(0)
        except (OSError, AttributeError):
            pass        # another C library


def model_bytes(model_path) -> int:
    """Memory needed to load and use the model (0 = unknown)."""
    try:
        return (Path(model_path) / 'model.bin').stat().st_size + MODEL_OVERHEAD
    except (OSError, TypeError):
        return 0


def _gb(value: float) -> str:
    return f'{value / 1024 ** 3:.1f}'.replace('.', ',') + ' GB'


def wait_for_model(model_path, update: Callable[..., None], *, wait: float = WAIT_SECONDS,
                   sleep: Callable[[float], None] = time.sleep) -> None:
    """Return when the model fits; raise :class:`NotEnoughMemory` when it does not after ``wait``."""
    needed = model_bytes(model_path)
    waited = 0.0
    while needed:
        free = available_bytes()
        if free is None or free >= needed:
            return
        if waited >= wait:
            raise NotEnoughMemory(
                f'Bellek yetersiz: bu model için yaklaşık {_gb(needed)} gerekiyor, boşta {_gb(free)} var. '
                'Bilgisayar donmasın diye başlatılmadı. Açık programları (özellikle tarayıcı sekmelerini) kapat ya da '
                'daha küçük bir model seçip yeniden dene; hazırlanan ses korunuyor.')
        update(message=f'Bellek bekleniyor: {_gb(needed)} gerekli, {_gb(free)} boş…')
        sleep(3.0)
        waited += 3.0


def card_bytes() -> tuple[int, int] | None:
    """``(free, total)`` memory of the first NVIDIA card; ``None`` when it cannot be read."""
    try:
        output = subprocess.run(['nvidia-smi', '--query-gpu=memory.free,memory.total', '--format=csv,noheader,nounits'],
                                capture_output=True, text=True, timeout=10, check=True).stdout
        free, total = output.splitlines()[0].split(',')
        return int(free) * 1024 ** 2, int(total) * 1024 ** 2
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def wait_for_card(model_path, update: Callable[..., None], *, wait: float = CARD_WAIT_SECONDS,
                  sleep: Callable[[float], None] = time.sleep) -> bool:
    """Wait while another program fills the card: the CPU is many times slower than a short wait.

    Returns ``False`` when the card stayed full (the caller tries it anyway, then the CPU).
    """
    try:
        needed = int((Path(model_path) / 'model.bin').stat().st_size * CARD_MODEL_SHARE) + CARD_OVERHEAD
    except (OSError, TypeError):
        return True
    waited = 0.0
    while True:
        card = card_bytes()
        if card is None or card[1] < needed or card[0] >= needed:
            return True
        if waited >= wait:
            return False
        update(message=f'Ekran kartını başka bir program kullanıyor: {_gb(needed)} gerekli, {_gb(card[0])} boş. '
                       'Boşalınca başlayacak…')
        sleep(5.0)
        waited += 5.0


def volunteer() -> None:
    """Ask the kernel to kill this process first (never the desktop) when memory runs out."""
    try:
        Path('/proc/self/oom_score_adj').write_text('900')
    except OSError:
        pass


def killed_message(exitcode: int | None) -> str:
    if exitcode == -9:
        return ('Bellek dolduğu için işletim sistemi ses işlemeyi durdurdu. Açık programları kapat ya da daha küçük bir '
                'model seçip yeniden dene; hazırlanan ses korunuyor.')
    return f'Ses işleme süreci beklenmedik biçimde kapandı (kod {exitcode}).'
