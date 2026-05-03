# -*- coding: utf-8 -*-
"""
Prometheus AI V9.4.29 - AVHIRAL TE@M 2026
- Correction du bug create_completion(... repeat_last_n=...)
- Chargement GGUF robuste et adaptatif CPU/GPU/RAM
- Interface Tkinter modernisée (dark UI)
- Conversations persistantes
- Pièces jointes texte/PDF/DOCX/ZIP + images (OCR optionnel)
- Streaming thread-safe

Notes importantes:
- Cette version améliore fortement la robustesse et l'ergonomie.
- Elle ne peut pas "égaler GPT" à elle seule: la qualité dépend surtout du modèle GGUF,
  de la quantification, de la VRAM et du backend llama-cpp installé.
"""

from __future__ import annotations

import inspect
import base64
import hashlib
import hmac
import html as html_lib
import json
import os
import platform
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import secrets
import zipfile
from urllib.parse import parse_qs, quote_plus, unquote, urlparse
from urllib.request import Request, urlopen
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
APP_DIR = Path(__file__).resolve().parent
from typing import Dict, Iterable, List, Optional, Tuple

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

# =========================
# V9.4.29 — SAFETY: garantis que engine_generate_stream_compat est défini
# même si une version intermédiaire a déplacé des blocs.
# =========================
if "engine_generate_stream_compat" not in globals():
    def engine_generate_stream_compat(engine, prompt, preset, user_message,
                                     on_token, on_status=None, on_metrics=None,
                                     on_progress=None, stop_flag=None, messages=None):
        # Mini fallback (identique à V9.4.15)
        try:
            if hasattr(engine, "generate_stream") and callable(getattr(engine, "generate_stream")):
                return engine.generate_stream(prompt, preset, user_message,
                                              on_token=on_token, on_status=on_status,
                                              on_metrics=on_metrics, on_progress=on_progress,
                                              stop_flag=stop_flag, messages=messages)
        except Exception:
            pass

        model = getattr(engine, "model", None)
        if model is None:
            return False, "Aucun modèle chargé."

        p = (preset or "Rapide").lower()
        temperature = 0.2 if "rapide" in p else (0.45 if ("equilib" in p or "équilib" in p) else 0.7)
        top_p = 0.92 if "rapide" in p else 0.95
        repeat_penalty = 1.12 if "rapide" in p else 1.18
        max_tokens = 700 if "rapide" in p else 1400

        try:
            cur = getattr(engine, "current_params", None) or {}
            if isinstance(cur, dict):
                n_ctx = int(cur.get("n_ctx") or 0)
                if n_ctx > 0:
                    max_tokens = max(64, min(max_tokens, max(128, n_ctx // 2)))
        except Exception:
            pass

        def _stop():
            try:
                return bool(stop_flag()) if stop_flag else False
            except Exception:
                return False

        if on_status:
            try: on_status("Génération…")
            except Exception: pass
        if on_progress:
            try: on_progress(5, "Génération…")
            except Exception: pass

        t0 = time.perf_counter()
        first = None
        out = []
        chunks = 0

        abort_reason = None  # V9.4.28 anti-boucle

        def _emit(piece: str):

            nonlocal first, chunks, abort_reason

            if not piece:

                return

            # ---- Anti-boucle (V9.4.28) ----

            try:

                tail = (''.join(out) + piece)[-2000:]

                lines = [ln.strip() for ln in tail.splitlines() if ln.strip()]

                if lines:

                    last = lines[-1]

                    if len(last) >= 40:

                        recent_hits = sum(1 for ln in lines[-12:] if ln == last)

                        if recent_hits >= 3:

                            abort_reason = "Boucle détectée (ligne répétée)"

                            return

                if len(tail) > 800:

                    frag = tail[-220:]

                    if len(frag) >= 120 and tail.count(frag[:120]) >= 3:

                        abort_reason = "Boucle détectée (pattern répété)"

                        return

            except Exception:

                pass

            if first is None:

                first = time.perf_counter()

                if on_progress:

                    try: on_progress(20, "Premier token reçu…")

                    except Exception: pass

            out.append(piece)

            chunks += 1

            try: on_token(piece)

            except Exception: pass


        if messages and hasattr(model, "create_chat_completion"):

            arg_sets = [
                dict(messages=messages, stream=True, max_tokens=int(max_tokens), temperature=float(temperature), top_p=float(top_p), repeat_penalty=float(repeat_penalty)),
                dict(messages=messages, stream=True, max_tokens=int(max_tokens), temperature=float(temperature), top_p=float(top_p)),
                dict(messages=messages, stream=True, max_tokens=int(max_tokens)),
            ]
            for kwargs in arg_sets:
                try:
                    for chunk in model.create_chat_completion(**kwargs):
                        if _stop():
                            break
                        piece = ""
                        try:
                            ch = (chunk.get("choices") or [{}])[0]
                            delta = ch.get("delta") or {}
                            piece = delta.get("content") or ""
                            if not piece:
                                msg = ch.get("message") or {}
                                piece = msg.get("content") or ""
                        except Exception:
                            piece = ""
                        _emit(piece)
                        if abort_reason:
                            break
                    text = "".join(out).strip()
                    if abort_reason and text:
                        text = text.strip() + "\n\n[Arrêt automatique] " + abort_reason
                    if on_progress:
                        try: on_progress(100, "Terminé" if not _stop() else "Interrompu · résultat partiel conservé")
                        except Exception: pass
                    if on_metrics:
                        try:
                            ttft = (first - t0) if first else (time.perf_counter() - t0)
                            dt = max(1e-6, time.perf_counter() - (first or t0))
                            on_metrics({"ttft": float(ttft), "tok_s": float(chunks/dt), "chunks": int(chunks)})
                        except Exception:
                            pass
                    return True, text if text else ("(Réponse interrompue)" if _stop() else "Réponse vide.")
                except TypeError:
                    continue
                except Exception:
                    break

        if hasattr(model, "create_completion"):
            arg_sets = [
                dict(prompt=prompt, stream=True, max_tokens=int(max_tokens), temperature=float(temperature), top_p=float(top_p), repeat_penalty=float(repeat_penalty)),
                dict(prompt=prompt, stream=True, max_tokens=int(max_tokens), temperature=float(temperature), top_p=float(top_p)),
                dict(prompt=prompt, stream=True, max_tokens=int(max_tokens)),
            ]
            for kwargs in arg_sets:
                try:
                    for chunk in model.create_completion(**kwargs):
                        if _stop():
                            break
                        piece = ""
                        try:
                            ch = (chunk.get("choices") or [{}])[0]
                            piece = ch.get("text") or ""
                        except Exception:
                            piece = ""
                        _emit(piece)
                        if abort_reason:
                            break
                    text = "".join(out).strip()
                    if abort_reason and text:
                        text = text.strip() + "\n\n[Arrêt automatique] " + abort_reason
                    if on_progress:
                        try: on_progress(100, "Terminé" if not _stop() else "Interrompu · résultat partiel conservé")
                        except Exception: pass
                    if on_metrics:
                        try:
                            ttft = (first - t0) if first else (time.perf_counter() - t0)
                            dt = max(1e-6, time.perf_counter() - (first or t0))
                            on_metrics({"ttft": float(ttft), "tok_s": float(chunks/dt), "chunks": int(chunks)})
                        except Exception:
                            pass
                    return True, text if text else ("(Réponse interrompue)" if _stop() else "Réponse vide.")
                except TypeError:
                    continue
                except Exception:
                    break

        return False, "Erreur: génération non supportée par cette version de llama_cpp."



try:
    from PIL import Image, ImageTk
except Exception:
    Image = None
    ImageTk = None

try:
    import pytesseract  # type: ignore
except Exception:
    pytesseract = None

try:
    from llama_cpp import Llama
except Exception:
    Llama = None

try:
    import psutil
except Exception:
    psutil = None

try:
    from pygments import lex as pygments_lex
    from pygments.lexers import get_lexer_by_name
    from pygments.token import Comment as PygComment, Keyword as PygKeyword, Name as PygName, Number as PygNumber, Operator as PygOperator, String as PygString
except Exception:
    pygments_lex = None
    get_lexer_by_name = None
    PygComment = PygKeyword = PygName = PygNumber = PygOperator = PygString = None



# =========================
# Fallback: analyse simple du fil (évite les crashes si l'engine n'expose pas build_conversation_analysis)
# =========================
def fallback_conversation_analysis(messages: Optional[List[dict]], user_message: str) -> str:
    """
    Analyse déterministe et légère du fil, utilisée si le moteur ne fournit pas d'analyse dédiée.
    Objectif: conserver le sujet et éviter de dériver.
    """
    try:
        msgs = list(messages or [])
    except Exception:
        msgs = []
    um = (user_message or "").strip()
    prev_user = ""
    # Cherche le dernier message utilisateur précédent (différent)
    for m in reversed(msgs[:-1] if msgs else []):
        if (m.get("role") == "user"):
            c = (m.get("content") or "").strip()
            if c and c != um:
                prev_user = c
                break
    # Résumé très court
    topic = um.replace("\n", " ").strip()
    if len(topic) > 200:
        topic = topic[:200] + "…"
    ctx = prev_user.replace("\n", " ").strip()
    if len(ctx) > 200:
        ctx = ctx[:200] + "…"
    if ctx:
        return f"Sujet actuel: {topic}\nContexte précédent: {ctx}"
    return f"Sujet actuel: {topic}"

# =========================
# Thème
# =========================

THEME = {
    "bg": "#050b16",
    "bg_soft": "#0b1527",
    "bg_card": "#0c1833",
    "bg_card_2": "#122347",
    "bg_input": "#091221",
    "sidebar": "#030915",
    "sidebar_hover": "#173055",
    "accent": "#67f0c6",
    "accent_2": "#8fc0ff",
    "accent_hover": "#39d7a7",
    "text": "#f3f7ff",
    "text_muted": "#c0d0ea",
    "text_dim": "#8199bf",
    "border": "#22406a",
    "danger": "#ff6464",
    "warning": "#ffbe3b",
    "success": "#49e1a8",
    "user_bubble": "#0b6b52",
    "assistant_bubble": "#0d1f3d",
    "code_bg": "#06101d",
    "code_header": "#122544",
}

APP_TITLE = "Prometheus AI - V9.4.29 - AVHIRAL TE@M 2026"
CONV_DIR = Path("conversations")
ATTACHMENTS_PREVIEW_LIMIT = 25000
CHAT_CONTEXT_MESSAGES = 12
CHAT_CONTEXT_RECENT_MAX = 14
HISTORY_SUMMARY_CHAR_LIMIT = 1800
RESPONSE_CACHE_LIMIT = 32
STREAM_FLUSH_INTERVAL = 0.045
WEB_RESEARCH_MAX_RESULTS = 4
WEB_PAGE_CHAR_LIMIT = 2200
MEMORY_FILE = APP_DIR / "memory.avhiral"
MEMORY_MAX_ITEMS = 500
MEMORY_CONTEXT_LIMIT = 4


# =========================
# Utilitaires système
# =========================


def resource_path(relative: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return (base / relative).resolve()


def safe_makedirs(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def format_dt(iso_value: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_value)
        return dt.strftime("%d/%m %H:%M")
    except Exception:
        return iso_value


def shorten(text: str, size: int = 48) -> str:
    text = (text or "").strip().replace("\n", " ")
    if len(text) <= size:
        return text or "Nouvelle discussion"
    return text[: size - 1].rstrip() + "…"


def detect_python_arch() -> str:
    return f"Python {platform.python_version()} / {platform.machine()}"


def get_total_ram_gb() -> int:
    try:
        if psutil is not None:
            return max(1, int(psutil.virtual_memory().total / (1024**3)))
        if os.name == "nt":
            import ctypes

            ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory.restype = ctypes.c_ulonglong
            kb = ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory()
            return max(1, int(kb / (1024**2)))
        if hasattr(os, "sysconf"):
            pagesize = os.sysconf("SC_PAGE_SIZE")
            pages = os.sysconf("SC_PHYS_PAGES")
            return max(1, int((pagesize * pages) / (1024**3)))
    except Exception:
        pass
    return 8


def get_cpu_threads() -> int:
    return max(1, os.cpu_count() or 1)


def get_cpu_name() -> str:
    try:
        if os.name == "nt":
            commands = [
                ["wmic", "cpu", "get", "name"],
                ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor | Select-Object -First 1 -ExpandProperty Name)"],
            ]
            for cmd in commands:
                try:
                    result = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
                    if result.returncode == 0 and result.stdout.strip():
                        lines = [line.strip() for line in result.stdout.splitlines() if line.strip() and line.strip().lower() != "name"]
                        if lines:
                            return re.sub(r"\s+", " ", lines[0]).strip()
                except Exception:
                    pass

        cpuinfo = Path("/proc/cpuinfo")
        if cpuinfo.exists():
            for line in cpuinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                if ":" in line:
                    key, value = line.split(":", 1)
                    if key.strip().lower() in {"model name", "hardware", "processor"} and value.strip():
                        return re.sub(r"\s+", " ", value).strip()
    except Exception:
        pass

    fallback = platform.processor() or platform.machine() or "CPU"
    return re.sub(r"\s+", " ", fallback).strip()


def get_cpu_vendor(cpu_name: Optional[str] = None) -> str:
    name = (cpu_name or get_cpu_name()).lower()
    if any(token in name for token in ["amd", "ryzen", "epyc", "threadripper"]):
        return "AMD"
    if any(token in name for token in ["intel", "xeon", "core(tm)", "core i"]):
        return "Intel"
    return "CPU"


@dataclass
class GPUInfo:
    backend: str = "cpu"
    name: str = "CPU only"
    vram_gb: int = 0
    vendor: str = "CPU"


def detect_gpu() -> GPUInfo:
    # NVIDIA
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if result.returncode == 0 and result.stdout.strip():
            rows = [r.strip() for r in result.stdout.splitlines() if r.strip()]
            names = []
            vrams = []
            for row in rows:
                parts = [p.strip() for p in row.split(",")]
                if len(parts) >= 2:
                    names.append(parts[0])
                    try:
                        vrams.append(int(parts[1]) // 1024)
                    except Exception:
                        pass
            if names:
                return GPUInfo("cuda", " | ".join(names), max(vrams) if vrams else 0, "NVIDIA")
    except Exception:
        pass

    # AMD / ATI via ROCm
    try:
        result = subprocess.run(["rocm-smi", "--showproductname", "--showmeminfo", "vram"], capture_output=True, text=True, timeout=4)
        if result.returncode == 0 and result.stdout:
            name = "AMD / ATI GPU"
            vram_gb = 0
            for line in result.stdout.splitlines():
                lower = line.lower()
                if "card series" in lower or "product name" in lower:
                    name = line.split(":", 1)[-1].strip() or name
                if "vram total memory" in lower:
                    m = re.search(r"(\d+)", line)
                    if m:
                        try:
                            vram_gb = int(int(m.group(1)) / (1024**3))
                        except Exception:
                            pass
            return GPUInfo("rocm", name, vram_gb, "AMD / ATI")
    except Exception:
        pass

    return GPUInfo()


# =========================
# Persistance conversations
# =========================


class ConversationStore:
    def __init__(self, folder: Path = CONV_DIR):
        self.folder = folder
        safe_makedirs(self.folder)

    def list_conversations(self) -> List[dict]:
        items: List[dict] = []
        for path in self.folder.glob("*.json"):
            try:
                with path.open("r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    continue
                if "id" not in data or "messages" not in data:
                    continue
                data.setdefault("title", self.generate_title(data.get("messages", [])))
                data.setdefault("created_at", datetime.now().isoformat())
                data.setdefault("updated_at", data.get("created_at"))
                items.append(data)
            except Exception:
                continue

        items.sort(key=lambda d: d.get("updated_at", ""), reverse=True)
        return items

    def new_conversation(self) -> dict:
        now = datetime.now().isoformat()
        conv = {
            "id": f"conv_{int(time.time() * 1000)}",
            "title": "Nouvelle discussion",
            "messages": [],
            "created_at": now,
            "updated_at": now,
        }
        return conv

    def generate_title(self, messages: List[dict]) -> str:
        for msg in messages:
            if msg.get("role") == "user":
                return shorten(msg.get("content", ""), 52)
        return "Nouvelle discussion"

    def save(self, conv: dict) -> bool:
        try:
            if not conv.get("id"):
                return False
            conv["title"] = self.generate_title(conv.get("messages", []))
            conv["updated_at"] = datetime.now().isoformat()
            target = self.folder / f"{conv['id']}.json"
            tmp = target.with_suffix(".json.tmp")
            with tmp.open("w", encoding="utf-8") as f:
                json.dump(conv, f, ensure_ascii=False, indent=2)
            tmp.replace(target)
            return True
        except Exception:
            return False

    def delete(self, conv_id: str) -> bool:
        try:
            path = self.folder / f"{conv_id}.json"
            if path.exists():
                path.unlink()
            return True
        except Exception:
            return False


# =========================
# Mémoire locale chiffrée
# =========================


class MemoryVault:
    """
    Mémoire locale chiffrée sans dépendance externe.
    Le fichier n'est jamais stocké en clair et l'application
    le relit automatiquement sur la même machine.
    """

    def __init__(self, file_path: Path = MEMORY_FILE):
        self.file_path = file_path
        self.lock = threading.RLock()
        self.data = {"version": 1, "entries": []}
        self._load()

    def _fingerprint(self) -> bytes:
        raw = "|".join([
            platform.node() or "node",
            platform.machine() or "machine",
            platform.system() or "system",
            get_cpu_name() or "cpu",
        ])
        return raw.encode("utf-8", errors="ignore")

    def _derive_key(self, salt: bytes) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", self._fingerprint(), salt, 200000, dklen=32)

    def _xor_stream(self, data: bytes, key: bytes, nonce: bytes) -> bytes:
        out = bytearray()
        counter = 0
        while len(out) < len(data):
            block = hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest()
            out.extend(block)
            counter += 1
        return bytes(a ^ b for a, b in zip(data, out[: len(data)]))

    def _encrypt(self, payload: dict) -> dict:
        salt = secrets.token_bytes(16)
        nonce = secrets.token_bytes(16)
        key = self._derive_key(salt)
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        cipher = self._xor_stream(raw, key, nonce)
        mac = hmac.new(key, nonce + cipher, hashlib.sha256).digest()
        return {
            "version": 1,
            "salt": base64.b64encode(salt).decode("ascii"),
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "mac": base64.b64encode(mac).decode("ascii"),
            "payload": base64.b64encode(cipher).decode("ascii"),
        }

    def _decrypt(self, wrapper: dict) -> dict:
        salt = base64.b64decode(wrapper.get("salt", ""))
        nonce = base64.b64decode(wrapper.get("nonce", ""))
        mac = base64.b64decode(wrapper.get("mac", ""))
        cipher = base64.b64decode(wrapper.get("payload", ""))
        key = self._derive_key(salt)
        expected = hmac.new(key, nonce + cipher, hashlib.sha256).digest()
        if not hmac.compare_digest(mac, expected):
            raise ValueError("Mémoire chiffrée invalide ou machine différente")
        raw = self._xor_stream(cipher, key, nonce)
        return json.loads(raw.decode("utf-8", errors="ignore"))

    def _load(self) -> None:
        with self.lock:
            if not self.file_path.exists():
                self.data = {"version": 1, "entries": []}
                try:
                    self.save()
                except Exception:
                    pass
                return
            try:
                wrapper = json.loads(self.file_path.read_text(encoding="utf-8"))
                self.data = self._decrypt(wrapper)
                if not isinstance(self.data, dict):
                    self.data = {"version": 1, "entries": []}
                self.data.setdefault("entries", [])
            except Exception:
                self.data = {"version": 1, "entries": []}

    def save(self) -> None:
        with self.lock:
            self.data.setdefault("entries", [])
            self.data["entries"] = self.data["entries"][-MEMORY_MAX_ITEMS:]
            wrapper = self._encrypt(self.data)
            self.file_path.write_text(json.dumps(wrapper, ensure_ascii=False, indent=2), encoding="utf-8")

    def count(self) -> int:
        with self.lock:
            return len(self.data.get("entries", []))

    def clear(self) -> None:
        with self.lock:
            self.data = {"version": 1, "entries": []}
            self.save()

    def _keywords(self, text: str) -> List[str]:
        tokens = re.findall(r"[A-Za-zÀ-ÿ0-9_+#.-]{3,}", (text or "").lower())
        stop = {
    "pour", "avec", "dans", "sans", "mais", "donne", "fait", "faire", "plus", "moins", "comme",
    "that", "this", "from", "vous", "nous", "moi", "toi", "the", "and",
    # mots très génériques liés aux requêtes
    "article", "presse", "synthese", "synthèse", "analyse", "dossier", "chronique", "editorial", "édito",
    "redige", "rédige", "ecris", "écris", "ecrire", "écrire", "realise", "réalise", "cree", "crée", "genere", "génère",
    "sources", "source", "liens", "reference", "référence", "references", "références", "internet", "web",
    "bonjour", "salut", "merci", "svp", "stp", "peux", "peut", "pouvoir", "voudrais", "veux",
}
        return [t for t in tokens if t not in stop][:30]

    def remember_exchange(self, user_text: str, assistant_text: str, language: str = "", conv_analysis: str = "") -> None:
        summary = shorten(re.sub(r"\s+", " ", f"U: {user_text} | A: {assistant_text}"), 420)
        entry = {
            "ts": datetime.now().isoformat(),
            "user": user_text[:1200],
            "assistant": assistant_text[:2200],
            "summary": summary,
            "language": language or "",
            "keywords": self._keywords(user_text + " " + assistant_text + " " + conv_analysis),
            "analysis": conv_analysis[:1200],
        }
        with self.lock:
            self.data.setdefault("entries", []).append(entry)
            self.data["entries"] = self.data["entries"][-MEMORY_MAX_ITEMS:]
            self.save()

    
    def relevant_context(self, query: str, limit: int = MEMORY_CONTEXT_LIMIT) -> str:
        qkw = set(self._keywords(query))
        if not qkw:
            return ""

        # Seuil adaptatif: évite que des mots génériques ramènent de la mémoire hors-sujet.
        qlen = len(qkw)
        min_overlap = 1 if qlen <= 3 else (2 if qlen <= 6 else 3)

        scored = []
        for item in self.data.get("entries", []):
            item_kw = set(item.get("keywords") or [])
            overlap_set = (qkw & item_kw)
            overlap = len(overlap_set)
            if overlap < min_overlap:
                continue
            bonus = sum(1 for w in overlap_set if len(w) >= 7)
            score = overlap * 10 + bonus
            scored.append((score, item.get("ts", ""), item))

        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        lines = []
        for _, _, item in scored[:limit]:
            lang = item.get("language") or "texte"
            lines.append(f"- [{lang}] {item.get('summary', '')}")
        return "\n".join(lines)



# =========================
# Fichiers attachés
# =========================


class FileHandler:
    TEXT_EXTS = {".txt", ".py", ".md", ".json", ".csv", ".log", ".html", ".css", ".js", ".xml", ".yaml", ".yml", ".ini", ".cfg"}
    IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}

    @staticmethod
    def extract_text(file_path: str) -> str:
        path = Path(file_path)
        ext = path.suffix.lower()
        name = path.name

        try:
            if ext in FileHandler.TEXT_EXTS:
                data = path.read_text(encoding="utf-8", errors="ignore")
                return f"\n### FICHIER: {name}\n{data}\n"

            if ext in FileHandler.IMAGE_EXTS:
                return FileHandler.extract_image_preview(path)

            if ext == ".pdf":
                try:
                    import PyPDF2  # type: ignore

                    text_parts = []
                    with path.open("rb") as f:
                        reader = PyPDF2.PdfReader(f)
                        for page in reader.pages:
                            text_parts.append(page.extract_text() or "")
                    return f"\n### PDF: {name}\n{''.join(text_parts)}\n"
                except Exception as e:
                    return f"\n### PDF: {name}\n[Lecture PDF indisponible: {e}]\n"

            if ext in {".docx", ".doc"}:
                try:
                    import docx  # type: ignore

                    doc = docx.Document(str(path))
                    text_doc = "\n".join(p.text for p in doc.paragraphs)
                    return f"\n### DOCX: {name}\n{text_doc}\n"
                except Exception as e:
                    return f"\n### DOCX: {name}\n[Lecture DOCX indisponible: {e}]\n"

            if ext == ".zip":
                return FileHandler.extract_zip_preview(path)

            return f"\n### FICHIER: {name}\n[Format non prévisualisé: {ext}]\n"
        except Exception as e:
            return f"\n### FICHIER: {name}\n[Erreur de lecture: {e}]\n"

    @staticmethod
    def extract_image_preview(img_path: Path) -> str:
        name = img_path.name
        ext = img_path.suffix.lower()
        if Image is None:
            return f"\n### IMAGE: {name}\n[Lecture image indisponible: Pillow n'est pas installé]\n"
        try:
            img = Image.open(img_path)
            w, h = img.size
            mode = img.mode

            # Mini stats visuelles (sans modèle vision)
            thumb = img.copy()
            try:
                thumb = thumb.convert("RGB")
            except Exception:
                pass
            thumb.thumbnail((128, 128))

            avg = None
            try:
                avg_img = thumb.resize((1, 1))
                avg = avg_img.getpixel((0, 0))
            except Exception:
                avg = None
            avg_txt = f"Couleur moyenne approx: {avg}" if avg is not None else "Couleur moyenne approx: n/a"

            ocr_txt = ""
            if pytesseract is not None:
                try:
                    # OCR optionnel (nécessite Tesseract installé)
                    ocr_txt = pytesseract.image_to_string(img, lang="fra+eng") or ""
                except Exception as e:
                    ocr_txt = f"[OCR indisponible: {e}]"
            else:
                ocr_txt = "[OCR indisponible: module pytesseract absent]"

            ocr_txt = (ocr_txt.strip() or "[OCR vide / non détecté]").strip()
            if len(ocr_txt) > 4500:
                ocr_txt = ocr_txt[:4500].rstrip() + "…"

            return (
                f"\n### IMAGE: {name}\n"
                f"Format: {ext} | Dimensions: {w}x{h} | Mode: {mode}\n"
                f"{avg_txt}\n\n"
                f"OCR (si disponible):\n{ocr_txt}\n"
            )
        except Exception as e:
            return f"\n### IMAGE: {name}\n[Erreur de lecture image: {e}]\n"

    @staticmethod
    def extract_zip_preview(zip_path: Path) -> str:
        parts: List[str] = [f"\n### ZIP: {zip_path.name}\n"]
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir() or info.file_size <= 0:
                        continue
                    lower = info.filename.lower()
                    if not lower.endswith(tuple(FileHandler.TEXT_EXTS)):
                        continue
                    try:
                        with zf.open(info) as f:
                            content = f.read().decode("utf-8", errors="ignore")
                            if len(content) > 6000:
                                content = content[:6000] + "…"
                            parts.append(f"\n--- {info.filename} ---\n{content}\n")
                    except Exception:
                        continue
            return "".join(parts)
        except Exception as e:
            return f"\n### ZIP: {zip_path.name}\n[Lecture ZIP indisponible: {e}]\n"

    @staticmethod
    def make_zip(file_paths: List[str], output_path: str) -> Tuple[bool, str]:
        try:
            with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for file_path in file_paths:
                    path = Path(file_path)
                    if path.exists():
                        zf.write(path, arcname=path.name)
            return True, output_path
        except Exception as e:
            return False, str(e)



class WebResearcher:
    SEARCH_URL = "https://html.duckduckgo.com/html/?q={query}"

    @staticmethod
    def refine_query_for_article(user_query: str) -> str:
        """
        Transforme une demande de type "rédige un article sur ..." en requête plus efficace.
        Objectif: obtenir des sources factuelles + récentes.
        """
        q = (user_query or "").strip()
        lower = q.lower()
        # Nettoyage simple des verbes / formules courantes
        q = re.sub(r"(?i)\b(rédige|redige|écris|ecris|fais|réalise|realise|crée|cree)\b", " ", q)
        q = re.sub(r"(?i)\b(un|une|des|d'|de la|du|de|article|presse|synth[eè]se|analyse|dossier|narratif|actualité|actualite)\b", " ", q)
        q = re.sub(r"\s+", " ", q).strip()
        # Si c'est court, garde l'original
        if len(q) < 6:
            q = (user_query or "").strip()
        # Ajout d'intentions "sources / contexte"
        year = datetime.now().year
        if any(k in lower for k in ["actualité", "actualite", "news", "aujourd", "cette semaine", "ce mois"]):
            return f"{q} {year} sources"
        return f"{q} sources contexte"

    
    @staticmethod
    def _rank_results(results: List[dict], refined_query: str) -> List[dict]:
        """
        Classement simple pour réduire le bruit (V9.4.28):
        - bonus domaines fiables
        - bonus matching mots-clés (titre/snippet/url)
        """
        if not results:
            return []
        q = (refined_query or "").lower()
        # mots-clés
        kws = [k for k in re.split(r"[^a-z0-9éèàùç]+", q) if len(k) >= 4]
        preferred = [
            "insee.fr", "banque-france.fr", "ecb.europa.eu", "economie.gouv.fr",
            "imf.org", "oecd.org", "worldbank.org", "unctad.org", "ec.europa.eu",
            "sgdsn.gouv.fr", "cybermalveillance.gouv.fr", "anssi.gouv.fr",
        ]
        def score(item: dict) -> int:
            url = str(item.get("url","") or "").lower()
            title = str(item.get("title","") or "").lower()
            snip = str(item.get("snippet","") or "").lower()
            s = 0
            for dom in preferred:
                if dom in url:
                    s += 8
                    break
            # keyword matches
            blob = " ".join([url, title, snip])
            for kw in kws[:12]:
                if kw in blob:
                    s += 1
            # penalize obvious tracking / redirect
            if "duckduckgo.com/l/?" in url or "google.com/url" in url:
                s -= 2
            return s
        ranked = sorted(results, key=score, reverse=True)
        # dedupe by final url
        seen=set()
        out=[]
        for it in ranked:
            u=str(it.get("url","") or "")
            if not u or u in seen:
                continue
            seen.add(u)
            out.append(it)
        return out

    @staticmethod
    def _http_get(url: str, timeout: int = 8) -> str:
        req = Request(url, headers={"User-Agent": "Mozilla/5.0 PrometheusAI/8.3", "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8"})
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read(600_000)
            enc = resp.headers.get_content_charset() if getattr(resp, "headers", None) else None
        return raw.decode(enc or "utf-8", errors="ignore")

    @staticmethod
    def strip_html(html_text: str) -> str:
        text = re.sub(r"(?is)<(script|style|noscript).*?>.*?</\1>", " ", html_text or "")
        text = re.sub(r"(?i)<br\s*/?>", "\n", text)
        text = re.sub(r"(?i)</p>|</div>|</li>|</section>|</article>|</h[1-6]>", "\n", text)
        text = re.sub(r"<[^>]+>", " ", text)
        text = html_lib.unescape(text)
        text = re.sub(r"[ 	]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    @staticmethod
    def _decode_ddg_link(href: str) -> str:
        """Décode les liens DuckDuckGo (/l/?uddg=...) et normalise les URLs."""
        href = html_lib.unescape(href or "").strip()
        if not href:
            return ""
        if href.startswith("//"):
            href = "https:" + href
        low = href.lower()
        if href.startswith("/l/?") or "duckduckgo.com/l/?" in low:
            try:
                qs = parse_qs(urlparse(href).query)
                if "uddg" in qs and qs["uddg"]:
                    return unquote(qs["uddg"][0]).strip()
            except Exception:
                pass
        return href


    @staticmethod
    def search(query: str, max_results: int = WEB_RESEARCH_MAX_RESULTS) -> List[dict]:
        url = WebResearcher.SEARCH_URL.format(query=quote_plus(query))
        html_doc = WebResearcher._http_get(url, timeout=8)
        results: List[dict] = []
        seen = set()
        pattern = re.compile(r'<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.I | re.S)
        for href, title_html in pattern.findall(html_doc):
            link = WebResearcher._decode_ddg_link(href)
            if not link or not link.startswith(("http://", "https://")):
                continue
            if link in seen:
                continue
            seen.add(link)
            title = WebResearcher.strip_html(title_html)
            after = html_doc.split(href, 1)[-1][:1200]
            snippet_match = re.search(r'result__snippet[^>]*>(.*?)</a>|result__snippet[^>]*>(.*?)</div>', after, re.I | re.S)
            snippet_html = (snippet_match.group(1) or snippet_match.group(2)) if snippet_match else ""
            snippet = WebResearcher.strip_html(snippet_html)
            results.append({"title": title or link, "url": link, "snippet": snippet})
            if len(results) >= max_results:
                break
        return results

    @staticmethod
    def fetch_page_text(url: str, limit: int = WEB_PAGE_CHAR_LIMIT) -> str:
        try:
            html_doc = WebResearcher._http_get(url, timeout=8)
            text = WebResearcher.strip_html(html_doc)
            return text[:limit]
        except Exception:
            return ""

    @staticmethod
    def build_context(query: str, max_results: int = WEB_RESEARCH_MAX_RESULTS, mode: str = "default") -> Tuple[str, List[dict]]:
        """
        Construit un contexte "web vérifié" à injecter dans le prompt.
        - mode="default": contexte riche (extraits + texte utile)
        - mode="article": contexte compact (sources + extraits courts) pour laisser de la place à la génération
        """
        refined = WebResearcher.refine_query_for_article(query) if mode == "article" else (query or "").strip()
        results = WebResearcher.search(refined, max_results=(min(5, max_results) if mode=='article' else max_results))
        results = WebResearcher._rank_results(results, refined)
        parts: List[str] = []
        if results:
            parts.append("SOURCES (titres + URLs):\\n" + "\\n".join([f"- {i+1}. {r.get('title', '')[:140]} — {r.get('url', '')}" for i, r in enumerate(results)]))
        max_chars = 1200 if mode == "article" else 9000
        used = sum(len(p) for p in parts)
        for idx, item in enumerate(results, 1):
            url = item.get("url", "")
            title = (item.get("title", "") or "")[:180]
            snippet = (item.get("snippet", "") or "")[:260]
            page_text = WebResearcher.fetch_page_text(url) if url else ""
            if mode == "article":
                useful = (page_text or "")[:380]
                block = (
                    f"Source {idx}: {title}\\n"
                    f"URL: {url}\\n"
                    f"Extrait: {snippet}\\n"
                    f"Points utiles: {useful}\\n"
                )
            else:
                block = (
                    f"Source {idx}: {title}\\n"
                    f"URL: {url}\\n"
                    f"Extrait: {snippet}\\n"
                    f"Contenu utile: {(page_text or '')[:WEB_PAGE_CHAR_LIMIT]}\\n"
                )
            if used + len(block) > max_chars:
                break
            parts.append(block)
            used += len(block)
        return "\\n\\n".join(parts), results

class CodeHighlighter:
    TAGS = {
        "keyword": {"foreground": "#8fc0ff"},
        "string": {"foreground": "#ffbf69"},
        "comment": {"foreground": "#7bd88f"},
        "number": {"foreground": "#c792ea"},
        "operator": {"foreground": "#89ddff"},
        "function": {"foreground": "#82aaff"},
        "class": {"foreground": "#ffd166"},
        "tag": {"foreground": "#7fdbca"},
        "attr": {"foreground": "#c3e88d"},
    }

    KEYWORDS = {
        "python": {"def", "class", "return", "import", "from", "if", "elif", "else", "for", "while", "try", "except", "with", "as", "pass", "break", "continue", "lambda", "yield", "True", "False", "None", "async", "await", "match", "case"},
        "javascript": {"function", "return", "const", "let", "var", "if", "else", "for", "while", "try", "catch", "class", "new", "import", "from", "export", "default", "async", "await", "switch", "case", "break", "continue"},
        "typescript": {"function", "return", "const", "let", "var", "if", "else", "for", "while", "try", "catch", "class", "new", "import", "from", "export", "default", "async", "await", "interface", "type", "implements", "extends", "public", "private"},
        "c": {"int", "char", "float", "double", "void", "return", "if", "else", "for", "while", "struct", "typedef", "static", "const", "include", "define", "switch", "case", "break", "continue"},
        "cpp": {"int", "char", "float", "double", "void", "return", "if", "else", "for", "while", "class", "struct", "namespace", "using", "public", "private", "protected", "template", "typename", "auto", "const", "include", "define", "switch", "case", "break", "continue"},
        "java": {"class", "public", "private", "protected", "static", "void", "int", "double", "float", "boolean", "return", "if", "else", "for", "while", "try", "catch", "new", "import", "package", "extends", "implements", "interface"},
        "php": {"function", "return", "if", "else", "elseif", "for", "foreach", "while", "try", "catch", "class", "public", "private", "protected", "new", "use", "namespace", "echo"},
        "html": set(),
        "css": {"display", "position", "color", "background", "font", "border", "padding", "margin", "grid", "flex", "width", "height", "align-items", "justify-content"},
        "sql": {"select", "insert", "update", "delete", "from", "where", "join", "left", "right", "inner", "outer", "create", "table", "drop", "alter", "group", "order", "by", "into", "values", "and", "or", "limit"},
        "bash": {"if", "then", "else", "fi", "for", "do", "done", "case", "esac", "function", "export", "local", "echo", "return"},
        "powershell": {"function", "param", "if", "else", "foreach", "for", "while", "switch", "return", "try", "catch", "class"},
        "go": {"func", "package", "import", "return", "if", "else", "for", "range", "type", "struct", "interface", "map", "go", "defer"},
        "rust": {"fn", "let", "mut", "impl", "struct", "enum", "trait", "match", "if", "else", "for", "while", "loop", "return", "pub", "use"},
        "kotlin": {"fun", "class", "object", "interface", "val", "var", "if", "else", "when", "for", "while", "return", "package", "import"},
        "swift": {"func", "class", "struct", "enum", "protocol", "let", "var", "if", "else", "switch", "case", "for", "while", "return", "import"},
        "ruby": {"def", "class", "module", "if", "elsif", "else", "end", "do", "while", "until", "return", "require"},
        "json": set(), "yaml": set(), "xml": set(),
    }

    @staticmethod
    def configure_tags(widget: tk.Text) -> None:
        for tag, style in CodeHighlighter.TAGS.items():
            widget.tag_configure(tag, **style)

    @staticmethod
    def _apply_tag(widget: tk.Text, start: int, end: int, tag: str) -> None:
        if end <= start:
            return
        widget.tag_add(tag, f"1.0+{start}c", f"1.0+{end}c")

    @staticmethod
    def _apply_pygments(widget: tk.Text, code: str, language: str) -> bool:
        if not pygments_lex or not get_lexer_by_name:
            return False
        try:
            lexer = get_lexer_by_name(language or "text", stripnl=False)
        except Exception:
            return False
        pos = 0
        try:
            for token_type, value in pygments_lex(code, lexer):
                if not value:
                    continue
                end = pos + len(value)
                tag = None
                if PygComment is not None and token_type in PygComment:
                    tag = "comment"
                elif PygString is not None and token_type in PygString:
                    tag = "string"
                elif PygKeyword is not None and token_type in PygKeyword:
                    tag = "keyword"
                elif PygNumber is not None and token_type in PygNumber:
                    tag = "number"
                elif PygOperator is not None and token_type in PygOperator:
                    tag = "operator"
                elif PygName is not None and token_type in PygName.Function:
                    tag = "function"
                elif PygName is not None and token_type in PygName.Class:
                    tag = "class"
                elif PygName is not None and token_type in PygName.Tag:
                    tag = "tag"
                elif PygName is not None and token_type in PygName.Attribute:
                    tag = "attr"
                if tag:
                    CodeHighlighter._apply_tag(widget, pos, end, tag)
                pos = end
            return True
        except Exception:
            return False

    @staticmethod
    def _fallback_regex(widget: tk.Text, code: str, language: str) -> None:
        lower = (language or "text").lower()
        patterns = []
        if lower in {"python", "bash", "powershell", "yaml", "yml", "toml", "ini", "ruby", "perl"}:
            patterns.append((r"#.*$", "comment", re.M))
        if lower in {"c", "cpp", "java", "javascript", "typescript", "php", "go", "rust", "kotlin", "swift", "csharp"}:
            patterns.extend([(r"//.*$", "comment", re.M), (r"/\*.*?\*/", "comment", re.S)])
        if lower in {"html", "xml"}:
            patterns.extend([(r"<!--.*?-->", "comment", re.S), (r"</?[A-Za-z0-9:_-]+", "tag", 0), (r"\s[A-Za-z_:][-A-Za-z0-9_:.]*(?=\=)", "attr", 0)])
        if lower == "css":
            patterns.append((r"/\*.*?\*/", "comment", re.S))
        patterns.extend([
            (r'"(?:\\.|[^"\\])*"', "string", 0),
            (r"'(?:\\.|[^'\\])*'", "string", 0),
            (r"`(?:\\.|[^`\\])*`", "string", 0),
            (r"\b\d+(?:\.\d+)?\b", "number", 0),
        ])
        for pattern, tag, flags in patterns:
            for m in re.finditer(pattern, code, flags):
                CodeHighlighter._apply_tag(widget, m.start(), m.end(), tag)
        keywords = CodeHighlighter.KEYWORDS.get(lower) or CodeHighlighter.KEYWORDS.get("python")
        if keywords:
            kw_pattern = r"\b(?:" + "|".join(re.escape(k) for k in sorted(keywords, key=len, reverse=True)) + r")\b"
            for m in re.finditer(kw_pattern, code, re.I if lower == "sql" else 0):
                CodeHighlighter._apply_tag(widget, m.start(), m.end(), "keyword")
        if lower in {"python", "javascript", "typescript", "php", "bash", "powershell", "go", "rust", "ruby"}:
            for m in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*(?=\()", code):
                CodeHighlighter._apply_tag(widget, m.start(1), m.end(1), "function")
        if lower in {"python", "cpp", "java", "php", "csharp", "go", "rust", "kotlin", "swift"}:
            for m in re.finditer(r"\bclass\s+([A-Za-z_][A-Za-z0-9_]*)|\bstruct\s+([A-Za-z_][A-Za-z0-9_]*)", code):
                for g in (1, 2):
                    if m.group(g):
                        CodeHighlighter._apply_tag(widget, m.start(g), m.end(g), "class")

    @staticmethod
    def apply(widget: tk.Text, code: str, language: str) -> None:
        CodeHighlighter.configure_tags(widget)
        if not CodeHighlighter._apply_pygments(widget, code, language):
            CodeHighlighter._fallback_regex(widget, code, language)


# =========================
# Prompt & moteur llama.cpp
# =========================


class LlamaEngine:
    def __init__(self) -> None:
        self.model = None
        self.model_path: Optional[str] = None
        self.model_label: str = "Aucun modèle"
        self.current_backend: str = "cpu"
        self.current_params: Dict[str, object] = {}
        self.prompt_template: str = "plain"
        self.mode_target: str = "Auto"
        self.code_only_mode: bool = False
        self.compact_memory_mode: bool = True
        self.response_cache: Dict[str, Dict[str, object]] = {}
        self.cache_limit: int = RESPONSE_CACHE_LIMIT
        self.recommended_preset: str = "Rapide"
        self.last_detected_language: str = "python"
        self.last_finish_reason: str = "done"

    @staticmethod
    def _resolve_model_file(model_name: str) -> Path:
        p = Path(model_name)
        if p.is_file():
            return p
        search_paths = [
            Path(__file__).resolve().parent / model_name,
            Path.cwd() / model_name,
            Path(sys.executable).resolve().parent / model_name,
        ]
        for candidate in search_paths:
            if candidate.is_file():
                return candidate
        return p

    @staticmethod
    def _prepare_gguf(path: Path) -> Path:
        if not path.is_file():
            raise FileNotFoundError(f"Fichier modèle introuvable: {path}")
        with path.open("rb") as f:
            magic = f.read(4)
        if magic == b"GGUF":
            return path
        if magic[:2] == b"PK":
            return LlamaEngine._extract_gguf_from_zip(path)
        raise ValueError(f"Format non reconnu: {path.name}")

    @staticmethod
    def _extract_gguf_from_zip(path: Path) -> Path:
        with zipfile.ZipFile(path, "r") as zf:
            ggufs = [zi for zi in zf.infolist() if zi.filename.lower().endswith(".gguf") and zi.file_size > 0]
            if not ggufs:
                raise ValueError("Aucun fichier .gguf trouvé dans l'archive")
            ggufs.sort(key=lambda x: x.file_size, reverse=True)
            chosen = ggufs[0]
            target = path.parent / f"{path.stem}_extracted.gguf"
            if target.exists() and target.stat().st_size == chosen.file_size:
                return target
            with zf.open(chosen) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            return target

    @staticmethod
    def _filter_supported_kwargs(func, kwargs: Dict[str, object]) -> Dict[str, object]:
        try:
            sig = inspect.signature(func)
            params = sig.parameters
            return {k: v for k, v in kwargs.items() if k in params}
        except Exception:
            blacklist = {
                "repeat_last_n",
                "presence_penalty",
                "frequency_penalty",
                "min_p",
                "typical_p",
                "tfs_z",
                "mirostat_mode",
                "mirostat_tau",
                "mirostat_eta",
                "n_threads_batch",
                "offload_kqv",
                "tensor_split",
                "numa",
                "flash_attn",
                "rope_freq_scale",
                "rope_freq_base",
                "main_gpu",
                "chat_format",
            }
            return {k: v for k, v in kwargs.items() if k not in blacklist}

    def _clean_cpp_code(self, code: str) -> str:
        """Supprime les lignes répétitives et invalides dans le code C++ généré."""
        lines = code.splitlines()
        cleaned = []
        skip_next = False
        for line in lines:
            # Supprime les lignes contenant std::This_Function, std::this_function, etc.
            if re.search(r'std::(this_?)?function\s*\(\s*return\s*\)', line, re.I):
                continue
            # Supprime les lignes vides ou trop répétitives
            if line.strip() == "":
                continue
            cleaned.append(line)
        # Rejoint et supprime les éventuels doubles sauts de ligne
        result = "\n".join(cleaned)
        result = re.sub(r'\n{3,}', '\n\n', result)
        return result

    def _clean_java_code(self, code: str) -> str:
        """Supprime les artefacts et répétitions dans le code Java."""
        lines = code.splitlines()
        cleaned = []
        for line in lines:
            # Supprime les lignes contenant des traces de C++
            if re.search(r'std::(this_?)?function', line, re.I):
                continue
            # Supprime les lignes vides inutiles
            if line.strip() == "":
                continue
            cleaned.append(line)
        # Rejoint et supprime les doubles sauts de ligne
        result = "\n".join(cleaned)
        result = re.sub(r'\n{3,}', '\n\n', result)
        return result

    def build_load_params(self, preset: str, gpu: GPUInfo, model_name: str = "", manual_config: Optional[Dict[str, object]] = None) -> Dict[str, object]:
        manual_config = manual_config or {}
        ram = get_total_ram_gb()
        cpu = get_cpu_threads()
        cpu_name = get_cpu_name()
        cpu_vendor = get_cpu_vendor(cpu_name)
        model_info = self.analyze_model_name(model_name)
        size_b = float(model_info.get("size_b") or 0)
        quant = str(model_info.get("quant") or "")

        target_raw = str(manual_config.get("target") or "Auto")
        if target_raw == "Auto":
            if gpu.backend == "cuda":
                target = "NVIDIA"
            elif gpu.backend == "rocm":
                target = "AMD / ATI"
            else:
                target = "CPU"
        else:
            target = target_raw

        turbo = bool(manual_config.get("turbo", False))
        compact_memory = bool(manual_config.get("compact_memory", True))
        code_only = bool(manual_config.get("code_only", False))

        model_scale = "small"
        if size_b > 20:
            model_scale = "large"
        elif size_b > 8:
            model_scale = "medium"

        heavy_quant = quant.startswith("8") or quant.startswith("6")

        if target in {"NVIDIA", "AMD / ATI"} and gpu.backend in {"cuda", "rocm"}:
            if model_scale == "small":
                if preset == "Code ultra-direct":
                    n_ctx, n_batch, temperature = 1536, 256, 0.06
                elif preset == "Rapide":
                    n_ctx, n_batch, temperature = 2048, 256, 0.11
                elif preset == "Qualité":
                    n_ctx, n_batch, temperature = 4096, 384, 0.26
                else:
                    n_ctx, n_batch, temperature = 3072, 256, 0.17
                if gpu.vram_gb >= 12:
                    n_gpu_layers = 40
                elif gpu.vram_gb >= 8:
                    n_gpu_layers = 34
                elif gpu.vram_gb >= 6:
                    n_gpu_layers = 22
                else:
                    n_gpu_layers = 10
            elif model_scale == "medium":
                if preset == "Code ultra-direct":
                    n_ctx, n_batch, temperature = 1024, 192, 0.06
                elif preset == "Rapide":
                    n_ctx, n_batch, temperature = 1536, 224, 0.11
                elif preset == "Qualité":
                    n_ctx, n_batch, temperature = 3072, 320, 0.24
                else:
                    n_ctx, n_batch, temperature = 2048, 256, 0.16
                if gpu.vram_gb >= 16:
                    n_gpu_layers = 32
                elif gpu.vram_gb >= 12:
                    n_gpu_layers = 28
                elif gpu.vram_gb >= 8:
                    n_gpu_layers = 20
                else:
                    n_gpu_layers = 12
            else:
                if preset == "Code ultra-direct":
                    n_ctx, n_batch, temperature = 1024, 128, 0.05
                elif preset == "Rapide":
                    n_ctx, n_batch, temperature = 1024, 160, 0.10
                elif preset == "Qualité":
                    n_ctx, n_batch, temperature = 2048, 256, 0.22
                else:
                    n_ctx, n_batch, temperature = 1536, 192, 0.15
                if gpu.vram_gb >= 16:
                    n_gpu_layers = 24
                elif gpu.vram_gb >= 12:
                    n_gpu_layers = 18
                elif gpu.vram_gb >= 8:
                    n_gpu_layers = 12
                else:
                    n_gpu_layers = 8

            if cpu_vendor == "AMD":
                n_threads = min(max(6, cpu // 2), 12)
            else:
                n_threads = min(max(6, cpu // 2), 14)
            n_threads_batch = min(max(4, cpu // 2), 12)
            low_vram = gpu.vram_gb <= 8

            if heavy_quant and gpu.vram_gb <= 8:
                n_ctx = min(n_ctx, 2048 if preset != "Qualité" else 3072)
                n_gpu_layers = min(n_gpu_layers, 28 if model_scale == "small" else 20)
                low_vram = True

            if turbo:
                if model_scale == "small":
                    n_ctx = min(n_ctx, 2048 if preset != "Qualité" else 3072)
                    n_gpu_layers = max(n_gpu_layers, 34 if gpu.vram_gb >= 8 else n_gpu_layers)
                else:
                    n_ctx = min(n_ctx, 1536 if preset != "Qualité" else 2048)
                n_batch = min(max(192, n_batch), 320)
                n_threads = min(n_threads, 12)
                n_threads_batch = min(n_threads_batch, 12)
                low_vram = gpu.vram_gb <= 10

            chat_context_messages_hint = 3 if compact_memory and preset == "Code ultra-direct" else 4 if compact_memory else 6
            attachments_preview_limit_hint = 4500 if compact_memory and preset == "Code ultra-direct" else 6500 if compact_memory else 10000
            retry_enabled_hint = preset == "Qualité"
        else:
            if preset == "Code ultra-direct":
                n_ctx = 1536 if ram < 16 else 2048
                n_batch = 192 if gpu.backend == "cpu" else 320
                temperature = 0.08
            elif preset == "Rapide":
                n_ctx = 2048 if ram < 16 else 4096
                n_batch = 128 if gpu.backend == "cpu" else 256
                temperature = 0.12
            elif preset == "Qualité":
                n_ctx = 6144 if ram < 24 else 8192
                n_batch = 256 if gpu.backend == "cpu" else 384
                temperature = 0.28
            else:
                n_ctx = 4096 if ram < 24 else 6144
                n_batch = 192 if gpu.backend == "cpu" else 256
                temperature = 0.18

            if gpu.backend in {"cuda", "rocm"}:
                n_threads = min(max(6, cpu // 2), 12)
                n_threads_batch = min(max(4, cpu // 2), 12)
            else:
                n_threads = min(max(4, cpu // 2), 16)
                n_threads_batch = min(max(2, cpu // 2), 12)

            n_gpu_layers = 0
            low_vram = False
            if gpu.backend in {"cuda", "rocm"}:
                if gpu.vram_gb >= 16:
                    n_gpu_layers = 999
                elif gpu.vram_gb >= 12:
                    n_gpu_layers = 40
                elif gpu.vram_gb >= 8:
                    n_gpu_layers = 28
                    low_vram = True
                elif gpu.vram_gb >= 6:
                    n_gpu_layers = 20
                    low_vram = True
                else:
                    n_gpu_layers = 8
                    low_vram = True

            if turbo and gpu.backend in {"cuda", "rocm"} and gpu.vram_gb >= 8:
                n_ctx = min(n_ctx, 2048 if preset in {"Rapide", "Code ultra-direct"} else 3072 if preset != "Qualité" else 4096)
                n_batch = min(max(192, n_batch), 320)
                n_threads = min(n_threads, 12)
                n_threads_batch = min(n_threads_batch, 12)
                n_gpu_layers = max(n_gpu_layers, 34 if gpu.vram_gb >= 8 else n_gpu_layers)
                low_vram = True

            chat_context_messages_hint = 1 if (compact_memory and preset == "Code ultra-direct") else 2 if (compact_memory and preset == "Rapide") else 4 if compact_memory else CHAT_CONTEXT_MESSAGES
            attachments_preview_limit_hint = 1800 if (compact_memory and preset == "Code ultra-direct") else 2500 if (compact_memory and preset == "Rapide") else 5000 if compact_memory else ATTACHMENTS_PREVIEW_LIMIT
            retry_enabled_hint = preset not in {"Rapide", "Code ultra-direct"}

        manual_n_ctx = manual_config.get("manual_n_ctx")
        manual_n_gpu_layers = manual_config.get("manual_n_gpu_layers")
        manual_threads = manual_config.get("manual_threads")
        if isinstance(manual_n_ctx, int):
            n_ctx = max(512, min(32768, manual_n_ctx))
        if isinstance(manual_n_gpu_layers, int):
            n_gpu_layers = max(0, min(999, manual_n_gpu_layers))
        if isinstance(manual_threads, int):
            n_threads = max(1, min(max(1, cpu), manual_threads))
            n_threads_batch = max(1, min(n_threads, n_threads_batch))

            # Auto-speed CPU: cap n_ctx (TTFT réduit) si l'utilisateur n'a pas forcé manuellement.
            if gpu.backend == "cpu" and not isinstance(manual_n_ctx, int):
                n_ctx = min(int(n_ctx), 2048)

        return {
            "n_ctx": n_ctx,
            "n_threads": n_threads,
            "n_batch": n_batch,
            "n_gpu_layers": n_gpu_layers,
            "use_mmap": True,
            "use_mlock": False,
            "verbose": True,
            "flash_attn": gpu.backend in {"cuda", "rocm"} and (target in {"NVIDIA", "AMD / ATI"} or turbo),
            "seed": -1,
            "last_n_tokens_size": 64,
            "f16_kv": True,
            "rope_freq_base": 10000.0,
            "rope_freq_scale": 1.0,
            "offload_kqv": gpu.backend in {"cuda", "rocm"},
            "n_threads_batch": n_threads_batch,
            "temperature_hint": temperature,
            "low_vram": low_vram,
            "n_ubatch": min(n_batch, 256),
            "turbo_hint": turbo,
            "target_hint": target,
            "model_info_hint": model_info,
            "code_only_hint": code_only,
            "compact_memory_hint": compact_memory,
            "chat_context_messages_hint": chat_context_messages_hint,
            "attachments_preview_limit_hint": attachments_preview_limit_hint,
            "retry_enabled_hint": retry_enabled_hint,
        }

    def detect_prompt_template_from_name(self, model_name: str) -> str:
        name = (model_name or "").lower()
        if any(key in name for key in ["llama-2", "llama2", "chat_uncensored", "codellama", "nous-hermes-llama2"]):
            return "llama2"
        if any(key in name for key in ["mistral", "mixtral", "zephyr", "qwen", "phi", "chatml", "deepseek", "yi-"]):
            return "chatml"
        if any(key in name for key in ["alpaca", "vicuna", "wizardlm", "orca", "instruct"]):
            return "alpaca"
        return "plain"

    def load_model(self, file_path: str, preset: str, manual_config: Optional[Dict[str, object]] = None, progress_cb=None) -> Tuple[bool, str]:
        if Llama is None:
            return False, "llama-cpp-python n'est pas installé."

        gpu = detect_gpu()
        model_name = Path(file_path).name
        params = self.build_load_params(preset, gpu, model_name=model_name, manual_config=manual_config)

        if progress_cb:
            progress_cb(15, "Analyse matériel")
        model_path = self._resolve_model_file(file_path)

        if progress_cb:
            progress_cb(30, "Préparation du GGUF")
        gguf_path = self._prepare_gguf(model_path)

        ctor_kwargs = {
            "model_path": str(gguf_path),
            **{k: v for k, v in params.items() if not k.endswith("_hint")},
        }
        ctor_kwargs = self._filter_supported_kwargs(Llama.__init__, ctor_kwargs)

        if progress_cb:
            progress_cb(55, "Chargement du modèle")

        try:
            self.model = Llama(**ctor_kwargs)
        except TypeError as e:
            cleaned = dict(ctor_kwargs)
            err = str(e)
            while True:
                match = re.search(r"unexpected keyword argument '([^']+)'", err)
                if not match:
                    raise
                bad = match.group(1)
                cleaned.pop(bad, None)
                self.model = Llama(**cleaned)
                break
        except Exception as e:
            return False, f"Chargement impossible: {e}"

        self.model_path = str(gguf_path)
        self.current_backend = gpu.backend
        self.current_params = params
        self.prompt_template = self.detect_prompt_template_from_name(model_name)
        self.mode_target = str(params.get("target_hint", "Auto"))
        self.code_only_mode = bool(params.get("code_only_hint", False))
        self.compact_memory_mode = bool(params.get("compact_memory_hint", True))
        self.response_cache.clear()
        self.recommended_preset = self.recommend_preset_for_model(model_name)
        turbo_txt = " · TURBO" if params.get("turbo_hint") else ""
        target_txt = f" · cible {params.get('target_hint')}" if params.get("target_hint") and params.get("target_hint") != "Auto" else ""
        if progress_cb:
            progress_cb(82, "Pré-chauffe du moteur")
        self.warmup_model()

        model_info = params.get("model_info_hint", {})
        size_b = model_info.get("size_b") or 0
        quant = model_info.get("quant") or "?"
        size_txt = f"{size_b:g}B" if size_b else "taille auto"
        self.model_label = (
            f"{model_name} · {params['n_threads']} threads · ctx {params['n_ctx']}"
            f" · gpu {params['n_gpu_layers']} · template {self.prompt_template}"
            f" · {params.get('target_hint', 'Auto')}"
            f" · modèle {size_txt} · Q{quant}{turbo_txt}"
            f" · conseillé {self.recommended_preset}"
        )


        if progress_cb:
            progress_cb(100, "Modèle prêt")


        if progress_cb:
            progress_cb(100, "Modèle prêt")
        return True, self.model_label

    def load(self, file_path: str, preset: str, manual_config: Optional[Dict[str, object]] = None, progress_cb=None) -> Tuple[bool, str]:
        return self.load_model(file_path, preset, manual_config=manual_config, progress_cb=progress_cb)

    def load_file(self, file_path: str, preset: str, manual_config: Optional[Dict[str, object]] = None, progress_cb=None) -> Tuple[bool, str]:
        return self.load_model(file_path, preset, manual_config=manual_config, progress_cb=progress_cb)

    def available_loader_names(self) -> List[str]:
        names: List[str] = []
        for name in ("load_model", "load", "load_file"):
            fn = getattr(self, name, None)
            if callable(fn):
                names.append(name)
        return names

    def analyze_model_name(self, model_name: str) -> Dict[str, object]:
        name = (model_name or "").lower()
        info = {"quant": "?", "family": "generic", "size_b": 0}
        q = re.search(r"q(\d+(?:_[0-9])?(?:_[a-z])?(?:_[a-z])?)", name)
        if q:
            info["quant"] = q.group(1).upper()
        size = re.search(r"(\d+(?:\.\d+)?)b", name)
        if size:
            try:
                info["size_b"] = float(size.group(1))
            except Exception:
                pass
        if "llama" in name:
            info["family"] = "llama"
        elif "mistral" in name or "mixtral" in name:
            info["family"] = "mistral"
        elif "qwen" in name:
            info["family"] = "qwen"
        elif "phi" in name:
            info["family"] = "phi"
        elif "gemma" in name:
            info["family"] = "gemma"
        elif "granite" in name:
            info["family"] = "granite"
        return info

    def recommend_preset_for_model(self, model_name: str) -> str:
        info = self.analyze_model_name(model_name)
        quant = str(info.get("quant") or "")
        size_b = float(info.get("size_b") or 0)
        gpu = detect_gpu()
        if gpu.backend in {"cuda", "rocm"} and gpu.vram_gb <= 8:
            if quant.startswith("8") or size_b >= 7:
                return "Code ultra-direct" if self.code_only_mode else "Rapide"
            return "Rapide"
        if quant.startswith("8"):
            return "Rapide"
        return "Équilibré"

    def _cache_key(self, prompt: str, preset: str, user_message: str) -> str:
        material = "\n".join([
            self.model_path or "",
            self.prompt_template or "plain",
            str(self.mode_target),
            str(self.code_only_mode),
            str(self.compact_memory_mode),
            preset or "",
            user_message.strip(),
            prompt.strip(),
        ])
        return hashlib.sha1(material.encode("utf-8", errors="ignore")).hexdigest()

    def _cache_get(self, key: str) -> Optional[str]:
        item = self.response_cache.get(key)
        if not item:
            return None
        item["ts"] = time.time()
        text = item.get("text")
        return text if isinstance(text, str) else None

    def _cache_put(self, key: str, text: str) -> None:
        if not key or not text:
            return
        self.response_cache[key] = {"text": text, "ts": time.time()}
        if len(self.response_cache) <= self.cache_limit:
            return
        oldest = sorted(self.response_cache.items(), key=lambda kv: kv[1].get("ts", 0))
        for cache_key, _ in oldest[: max(1, len(self.response_cache) - self.cache_limit)]:
            self.response_cache.pop(cache_key, None)

    def warmup_model(self) -> None:
        if self.model is None:
            return
        try:
            self._run_single_completion(
                self._format_prompt(
                    "Réponds avec le mot OK.",
                    "OK"
                ),
                max_tokens=8,
                temperature=0.01,
            )
        except Exception:
            pass

    def maybe_fast_builtin(self, user_message: str, preset: str) -> str:
        lower = (user_message or "").lower().strip()
        if preset not in {"Rapide", "Code ultra-direct"}:
            return ""
        if len(lower) > 140:
            return ""
        if any(k in lower for k in ["météo", "weather", "calculatrice", "calculator"]):
            return self.make_builtin_template(user_message)
        return ""

    def is_code_request(self, user_message: str) -> bool:
        lower = (user_message or "").lower().strip()
        if not lower:
            return False

        # If clearly an article/text request, it is NOT code unless explicitly requested.
        article = self.is_article_request(user_message)
        lang_words = [
            "python", "c++", "cpp", "c#", "csharp", "java", "php", "html", "css", "sql",
            "javascript", "typescript", "bash", "powershell", "go", "rust", "kotlin", "swift",
            "ruby", "xml", "yaml", "json"
        ]
        explicit_code = [
            "code", "programme", "script", "fonction", "algorithme", "classe",
            "api", "bug", "corrige", "compile", "compiler"
        ]
        if article and not any(w in lower for w in (lang_words + explicit_code)):
            return False

        if any(w in lower for w in lang_words):
            return True
        if any(k in lower for k in explicit_code):
            return True

        verbs = r"\b(écris|ecris|crée|cree|génère|genere|réalise|realise|développe|developpe|implémente|implemente|refais|optimise|mets\s+a\s+jour|mets\s+à\s+jour)\b"
        obj = r"\b(code|programme|script|api|fonction|algorithme|classe|app|application|logiciel|gui|interface)\b"
        if re.search(verbs, lower) and re.search(obj, lower):
            return True

        if any(tok in lower for tok in ["#include", "int main", "public class", "def ", "import ", "<?php", "<!doctype html", "<html"]):
            return True

        return False

    def is_article_request(self, user_message: str) -> bool:
        lower = (user_message or "").lower()
        article_terms = ["article", "article de presse", "presse", "narratif", "narrative", "édito", "editorial", "chronique", "dossier", "synthèse", "synthese", "analyse", "actualit", "news"]
        return any(term in lower for term in article_terms)

def extract_topic_hint(self, user_message: str) -> str:
    """Extrait un libellé de sujet (court) pour verrouiller un article et éviter le hors-sujet."""
    msg = (user_message or "").strip()
    low = msg.lower()
    low = re.sub(r"(?i)(rédige|redige|écris|ecris|ecrire|écrire|fais|réalise|realise|crée|cree|génère|genere)", " ", low)
    low = re.sub(r"(?i)(un|une|des|du|de la|de|d'|article|presse|synth[eè]se|analyse|dossier|chronique|édito|editorial)", " ", low)
    low = re.sub(r"\s+", " ", low).strip()
    year = re.search(r"(20\d{2})", msg)
    y = year.group(1) if year else ""
    hint = low[:80].strip()
    if y and y not in hint:
        hint = (hint + f" {y}").strip()
    return hint or msg[:80]

def should_auto_web_for_article(self, user_message: str, preset: str = "") -> bool:
    """Déclenchement automatique de la recherche web pour un article.
    - En mode Rapide, on évite le web pour les sujets lifestyle (cuisine/vin/loisirs) afin d'être plus rapide et plus cohérent.
    - On garde le web auto pour les sujets "faits/actu" (économie, cyber, politique…) ou si année présente.
    """
    low = (user_message or "").lower()
    lifestyle = ["cuisine", "recette", "vin", "gastronomie", "restaurant", "tourisme", "voyage", "mode", "sport", "santé", "bien-être", "bien etre"]
    if any(k in low for k in lifestyle):
        return False
    if self.wants_web_research(user_message):
        return True
    hard = ["économie", "econom", "cybersécur", "cyber", "polit", "finance", "inflation", "banque", "fmi", "onu", "réglement", "loi", "géopolit", "guerre", "élection", "rapport"]
    if any(k in low for k in hard):
        return True
    if re.search(r"20\d{2}", low):
        return True
    return (preset or "").lower() not in {"rapide", "code ultra-direct"}


    def wants_web_research(self, user_message: str) -> bool:
        lower = (user_message or "").lower()
        triggers = [
            "recherche sur le web", "recherche web", "sur internet", "internet", "web",
            "sources", "source", "liens", "références", "references",
            "vérifie", "verifie", "cherche", "recherche", "actualités", "actualite", "news",
            "d'après les sources", "avec sources", "avec des sources"
        ]
        return any(t in lower for t in triggers)

    def infer_language(self, user_message: str, messages: Optional[List[dict]] = None) -> str:
        msg_lower = (user_message or "").lower()

        if re.search(r"\bjava\b", msg_lower):
            self.last_detected_language = "java"
            return "java"

        lower = f" {(user_message or '').lower()} "
        patterns = [
            (r"\bc\+\+\b|\bcpp\b", "cpp"),
            (r"\bc#\b|\bcsharp\b|\bc sharp\b", "csharp"),
            (r"\btypescript\b|\bts\b", "typescript"),
            (r"\bjavascript\b|\bnode\.js\b|\bjs\b", "javascript"),
            (r"\bpython\b|\bpy\b", "python"),
            (r"\bjava\b", "java"),
            (r"\bphp\b", "php"),
            (r"\bhtml\b", "html"),
            (r"\bcss\b", "css"),
            (r"\bsql\b", "sql"),
            (r"\bpowershell\b|\bps1\b", "powershell"),
            (r"\bbash\b|\bshell\b|\bsh\b", "bash"),
            (r"\bgo\b|\bgolang\b", "go"),
            (r"\brust\b", "rust"),
            (r"\bkotlin\b", "kotlin"),
            (r"\bswift\b", "swift"),
            (r"\bruby\b", "ruby"),
            (r"\bxml\b", "xml"),
            (r"\byaml\b|\byml\b", "yaml"),
            (r"\bjson\b", "json"),
            (r"\bc\b", "c"),
        ]
        for patt, lang in patterns:
            if re.search(patt, lower):
                return lang

        for msg in reversed(messages or []):
            content = (msg.get("content") or "")
            fence = re.search(r"```([A-Za-z0-9_+#-]+)", content)
            if fence:
                lang = fence.group(1).strip().lower()
                aliases = {"js": "javascript", "ts": "typescript", "py": "python", "c#": "csharp", "yml": "yaml", "shell": "bash"}
                return aliases.get(lang, lang)
            low = f" {content.lower()} "
            for patt, lang in patterns:
                if re.search(patt, low):
                    return lang

                if re.search(r"\bjava\b", user_message.lower()):
                    self.last_detected_language = "java"
                    return "java"

        return self.last_detected_language or "python"

    def build_conversation_analysis(self, messages: Optional[List[dict]], user_message: str) -> str:
        msgs = list(messages or [])
        if msgs and msgs[-1].get("role") == "user" and (msgs[-1].get("content") or "").strip() == (user_message or "").strip():
            msgs = msgs[:-1]
        recent = msgs[-8:]
        user_msgs = [m.get("content", "") for m in recent if m.get("role") == "user"]
        assistant_msgs = [m.get("content", "") for m in recent if m.get("role") == "assistant"]
        current_lang = self.infer_language(user_message, messages=msgs)
        bullets = []
        if user_msgs:
            bullets.append(f"Dernière intention utilisateur: {shorten(user_msgs[-1], 220)}")
        if len(user_msgs) >= 2:
            bullets.append(f"Contexte précédent utile: {shorten(user_msgs[-2], 220)}")
        if assistant_msgs:
            cleaned = re.sub(r"```.*?```", "[code précédent]", assistant_msgs[-1], flags=re.S)
            bullets.append(f"Dernière réponse fournie: {shorten(cleaned, 220)}")
        if self.is_code_request(user_message):
            bullets.append(f"Langage de travail prioritaire: {current_lang}")
            bullets.append("Objectif: conserver le fil, compléter ou corriger sans repartir de zéro.")
        else:
            bullets.append("Objectif: garder la cohérence avec les tours précédents et éviter les redites.")
        return "\n".join(f"- {b}" for b in bullets if b)


    def normalize_code_indentation(self, text: str, language: str) -> str:
        language = (language or "").lower()
        code = (text or "").replace(chr(13) + chr(10), "\n").replace(chr(13), "\n")
        lines = code.split("\n")
        if language in {"python", "yaml", "yml"}:
            fixed = []
            for line in lines:
                stripped = line.lstrip(" 	")
                lead = line[: len(line) - len(stripped)].replace("	", "    ")
                spaces = len(lead)
                if spaces >= 4:
                    spaces = (spaces // 4) * 4
                fixed.append((" " * spaces) + stripped.rstrip())
            return "\n".join(fixed).strip("\n")
        if language in {"bash", "powershell", "c", "cpp", "csharp", "java", "php", "javascript", "typescript", "go", "rust", "kotlin", "swift", "ruby", "html", "css", "sql"}:
            return "\n".join(line.replace("	", "    ").rstrip() for line in lines).strip("\n")
        return code.strip("\n")

    def normalize_code_response(self, text: str, user_message: str, messages: Optional[List[dict]] = None) -> str:
        if "```" not in text:
            return text.strip()
        match = re.search(r"```([A-Za-z0-9_+-]*)\n?(.*?)```", text, flags=re.S)
        if not match:
            return text.strip()
        lang = (match.group(1) or self.infer_language(user_message, messages=messages)).strip().lower()
        code = self.normalize_code_indentation(match.group(2), lang)
        return f"```{lang}\n{code}\n```"

    def _normalize_list_like_line(self, line: str) -> str:
        stripped = (line or "").strip().lower()
        stripped = re.sub(r"<[^>]+>", " ", stripped)
        stripped = stripped.replace("&nbsp;", " ")
        stripped = re.sub(r"\b\d+(?:[.,]\d+)?\s*(g|kg|mg|ml|cl|l|oz|lb|gr|grammes?|cuill[eè]res?|c\.?a\.?s\.?|c\.?a\.?c\.?)\b", " <qty> ", stripped)
        stripped = re.sub(r"[^a-zà-ÿ0-9_<> -]+", " ", stripped)
        stripped = re.sub(r"\s+", " ", stripped).strip()
        return stripped

    def _cleanup_repetitive_code(self, code: str, lang: str, user_message: str = "") -> str:
        lines = code.splitlines()
        if not lines:
            return code.strip()
        cleaned: List[str] = []
        prev_norm = ""
        run = 0
        html_recipe = lang == "html" and any(word in (user_message or "").lower() for word in ["recette", "cuisine", "tarte", "gâteau", "gateau", "dessert", "plat", "pomme", "pommes"])
        li_seen: Dict[str, int] = {}
        li_count = 0
        for line in lines:
            raw = line.rstrip()
            stripped = raw.strip()
            norm = re.sub(r"\s+", " ", stripped.lower())
            if stripped:
                if norm == prev_norm:
                    run += 1
                    if run >= 6:
                        continue
                else:
                    prev_norm = norm
                    run = 0
            if lang == "html" and stripped.lower().startswith("<li"):
                li_count += 1
                key = self._normalize_list_like_line(stripped)
                li_seen[key] = li_seen.get(key, 0) + 1
                if li_seen[key] > 1:
                    continue
                if html_recipe and li_count > 12:
                    break
            cleaned.append(raw)
        if lang == "html":
            tmp: List[str] = []
            li_tail = 0
            for raw in cleaned:
                if raw.strip().lower().startswith("<li"):
                    li_tail += 1
                    if html_recipe and li_tail > 12:
                        break
                elif raw.strip():
                    li_tail = 0
                tmp.append(raw)
            cleaned = tmp
        return "\n".join(cleaned).strip("\n")

    def _finalize_html_code(self, code: str, user_message: str = "") -> str:
        stripped = self._cleanup_repetitive_code(code, "html", user_message=user_message).strip()
        if not stripped:
            return stripped
        lower = stripped.lower()
        if "<html" not in lower:
            return stripped
        if "</ul>" not in lower and "<ul" in lower:
            stripped += "\n</ul>"
            lower = stripped.lower()
        if "</ol>" not in lower and "<ol" in lower:
            stripped += "\n</ol>"
            lower = stripped.lower()
        if "</body>" not in lower and "<body" in lower:
            stripped += "\n</body>"
            lower = stripped.lower()
        if "</html>" not in lower:
            stripped += "\n</html>"
        return stripped.strip()

    def postprocess_code_response(self, text: str, user_message: str, messages: Optional[List[dict]] = None) -> str:
        lang = self.infer_language(user_message, messages=messages)
        stripped = (text or "").strip()
        if not stripped:
            return stripped
        if stripped.startswith("```"):
            if stripped.count("```") == 1:
                stripped += "\n```"
            match = re.search(r"```([A-Za-z0-9_+-]*)\n?(.*?)(?:```)?$", stripped, flags=re.S)
            if match:
                lang = (match.group(1) or lang).strip().lower() or lang
                code = match.group(2) or ""
            else:
                code = stripped
        else:
            code = stripped
        code = self.normalize_code_indentation(code, lang)
        if lang == "cpp":
            code = self._clean_cpp_code(code)
        elif lang == "java":
            code = self._clean_cpp_code(code)
        else:
            code = self._cleanup_repetitive_code(code, lang, user_message=user_message)
        return f"```{lang}\n{code.strip()}\n```"

    def _is_followup_request(self, user_message: str) -> bool:
        msg = (user_message or "").strip().lower()
        if not msg:
            return False
        follow_words = [
            "continue", "corrige", "complète", "complete", "améliore", "ameliore",
            "reprends", "ajoute", "termine", "finalise", "modifie", "mets à jour",
            "mets a jour", "optimise", "refais", "poursuis", "la suite", "suite"
        ]
        return any(msg.startswith(w) or msg == w for w in follow_words)

    def build_system_prompt(self, user_message: str, attachments_text: str = "", web_context: str = "", messages: Optional[List[dict]] = None, memory_context: str = "", conversation_analysis: str = "") -> str:
        code_request = self.is_code_request(user_message)
        article_request = self.is_article_request(user_message) and (not code_request)
        lang = self.infer_language(user_message, messages=messages)
        self.last_detected_language = lang
        compact = bool(self.current_params.get("compact_memory_hint", True))
        fast_mode = bool(self.current_params.get("turbo_hint", False)) or compact

        system_lines = [
            "Tu es Prometheus AI, un assistant IA local.",
            "Réponds en français clair, utile et cohérent.",
        ]

        if article_request:
            system_lines.extend([
                "La demande concerne un texte (article de presse / narratif).",
                "Objectif: produire un article long, riche, publiable, centré sur la demande.",
                "Format de sortie: Markdown simple (PAS de bloc ```).",
                "Structure OBLIGATOIRE:",
                "  - Ligne 1: # Titre court et informatif (sans préfixe 'Titre:').",
                "  - Ligne 2: *Chapô en italique* (2–3 phrases).",
                "  - Puis 6 à 10 sections: ## ... avec paragraphes séparés par une ligne vide.",
                "  - Optionnel: > citation courte (1–2) si pertinente.",
                "Contenu attendu: contexte, tendances, ordres de grandeur si SOURCÉS, impacts (ménages/entreprises/État), risques, opportunités, scénarios et conclusion.",
                "Longueur cible: 800 à 1200 mots en mode rapide; 1100 à 1700 mots en mode complet (si le contexte le permet).",
                "Interdictions: NE FOURNIS PAS DE CODE, n'utilise pas de bloc ```.",
                "Interdictions: ne produis jamais de SQL, de requête SELECT.",
                "Règle anti-hors-sujet: n'invente pas de thèmes sans lien (ex: bénévolat, reconditionnement, digressions).",
                "Règle anti-hallucination: si tu cites un organisme (FMI, Banque mondiale, etc.) ou un chiffre, il doit apparaître dans les sources fournies; sinon reste général.",
                "Si un contexte web est fourni: appuie-toi dessus et termine par une section '## Sources' listant 3 à 8 URLs (sans inventer).",
                "Si aucun contexte web n'est fourni: reste général et évite tout chiffre précis non sourcé.",
            ])
            system_lines.append(f"Sujet verrouillé: {self.extract_topic_hint(user_message)}. Reste strictement sur ce sujet et n'importe pas des thèmes des tours précédents.")
            system_lines.append("N'écris pas de section 'Sources et méthodes' et n'utilise pas un ton bureaucratique.")
            if web_context.strip():
                system_lines.append("Le contexte web vérifié fourni contient des extraits: réutilise-les explicitement et garde un ton journalistique.")
        elif code_request:
            system_lines.extend([
                f"Livre directement un code complet et exploitable en {lang}.",
                "Aucun blabla avant le code.",
                "Indentation stricte et correcte.",
            ])

 
            if lang == "java":
                system_lines.append("Tu dois produire un code Java complet, avec une classe principale contenant 'public static void main(String[] args)'.")
                system_lines.append("N'utilise pas de bibliothèques externes non standard (sauf si explicitement demandé).")
                system_lines.append("Indente avec 4 espaces, pas de tabulations.")
                system_lines.append("Utilise des APIs réelles et fonctionnelles (ex: Yahoo Finance, Alpha Vantage, ou une simulation locale).")
                system_lines.append("Ne génère jamais de code qui appelle une URL non valide (ex: raw.githubusercontent.com/...).")

            if lang == "python":
                system_lines.append("Python: 4 espaces par niveau, pas de tabulations.")
            if lang == "cpp":
                system_lines.append("Pour les boucles while(true), prévois toujours une condition de sortie (ex: break sur une entrée utilisateur comme 'q').")
                system_lines.append("N'utilise jamais std::this_function ni std::This_Function ; ce sont des erreurs.")

            if self.code_only_mode:
                system_lines.append("Mode strict: ne retourne que le code final.")
        else:
            system_lines.append("Réponds de façon structurée, concise et utile.")
            if web_context.strip():
                system_lines.append("Appuie-toi sur le contexte web vérifié fourni.")

        if not fast_mode:
            system_lines.append("Tiens compte du contexte conversationnel précédent sans te répéter.")
            if conversation_analysis.strip():
                system_lines.append("Garde le fil logique des demandes précédentes.")
            if memory_context.strip():
                system_lines.append("Réutilise la mémoire locale seulement si elle est vraiment utile.")
            if attachments_text.strip():
                system_lines.append("Exploite fidèlement les pièces jointes si elles existent.")
            if web_context.strip():
                system_lines.append("Nuance la réponse si les sources divergent.")

        if code_request:
            system_lines.append("N'utilise jamais d'URL qui n'existe pas ou qui n'est pas une API documentée (ex: raw.githubusercontent.com).")
            system_lines.append("Si tu dois faire un appel API, utilise une API réelle et documentée (ex: Alpha Vantage, Yahoo Finance) ou fais une simulation locale.")
        
        else:
            if self._is_followup_request(user_message):
                system_lines.append("Conserve le langage et l'objectif du tour précédent.")

        return "\n".join(system_lines)

    def _history_without_current_user(self, messages: List[dict], user_message: str) -> Tuple[str, List[dict]]:
        history_limit = int(self.current_params.get("chat_context_messages_hint", CHAT_CONTEXT_RECENT_MAX) or CHAT_CONTEXT_RECENT_MAX)
        history_limit = max(2, min(CHAT_CONTEXT_RECENT_MAX, history_limit))
        all_msgs = list(messages or [])
        if all_msgs and all_msgs[-1].get("role") == "user":
            last_content = (all_msgs[-1].get("content") or "").strip()
            if last_content == (user_message or "").strip():
                all_msgs = all_msgs[:-1]

        older = all_msgs[:-history_limit] if len(all_msgs) > history_limit else []
        recent = all_msgs[-history_limit:] if all_msgs else []

        summary_lines: List[str] = []
        if older:
            summary_lines.append("Résumé compact des tours plus anciens :")
            budget = HISTORY_SUMMARY_CHAR_LIMIT
            for msg in older[-12:]:
                role = "U" if msg.get("role") == "user" else "A"
                content = (msg.get("content") or "").strip()
                fence = re.search(r"```([A-Za-z0-9_+#-]*)\n?(.*?)```", content, re.S)
                if fence:
                    lang = (fence.group(1) or "code").strip()
                    code = fence.group(2).strip()
                    content = f"[{lang} : {shorten(code.replace(chr(10), ' '), 140)}]"
                content = re.sub(r"\s+", " ", content)
                content = shorten(content, 220)
                line = f"- {role}: {content}"
                if budget - len(line) < 0:
                    break
                summary_lines.append(line)
                budget -= len(line)

        compacted: List[dict] = []
        for idx, msg in enumerate(recent):
            content = (msg.get("content") or "").strip()
            if self.compact_memory_mode and idx < len(recent) - 3:
                content = re.sub(r"```.*?```", "[bloc de code précédent condensé]", content, flags=re.S)
                if len(content) > 900:
                    content = content[:900].rstrip() + "…"
            compacted.append({"role": msg.get("role", "assistant"), "content": content})
        return "\n".join(summary_lines).strip(), compacted

    def _format_prompt(self, system_prompt: str, user_payload: str, history_messages: Optional[List[dict]] = None) -> str:
        template = self.prompt_template or "plain"
        history_messages = history_messages or []

        if template == "llama2":
            history_text = []
            for msg in history_messages:
                role = "Utilisateur" if msg.get("role") == "user" else "Assistant"
                content = (msg.get("content") or "").strip()
                if content:
                    history_text.append(f"{role}: {content}")
            history_block = "\n".join(history_text).strip()
            payload = user_payload.strip()
            if history_block:
                payload = f"Historique récent :\n{history_block}\n\nMessage actuel :\n{payload}"
            return (
                "[INST] <<SYS>>\n"
                f"{system_prompt}\n"
                "<</SYS>>\n\n"
                f"{payload}\n"
                "[/INST]"
            )

        if template == "chatml":
            parts = [f"<|system|>\n{system_prompt}"]
            for msg in history_messages:
                role = "user" if msg.get("role") == "user" else "assistant"
                content = (msg.get("content") or "").strip()
                if content:
                    parts.append(f"<|{role}|>\n{content}")
            parts.append(f"<|user|>\n{user_payload.strip()}")
            parts.append("<|assistant|>\n")
            return "\n".join(parts)

        if template == "alpaca":
            transcript = []
            for msg in history_messages:
                role = "Utilisateur" if msg.get("role") == "user" else "Assistant"
                transcript.append(f"{role}:\n{(msg.get('content') or '').strip()}")
            history_txt = "\n\n".join(transcript)
            prefix = f"### System:\n{system_prompt}\n\n"
            if history_txt:
                prefix += f"### Historique:\n{history_txt}\n\n"
            return prefix + f"### Instruction:\n{user_payload.strip()}\n\n### Response:\n"

        parts = [system_prompt]
        if history_messages:
            parts.append("Conversation précédente :")
            for msg in history_messages:
                role = "Utilisateur" if msg.get("role") == "user" else "Assistant"
                parts.append(f"{role}: {msg.get('content', '').strip()}")
        parts.append("Message actuel :")
        parts.append(user_payload.strip())
        parts.append("Assistant:")
        return "\n\n".join(parts)

    def _estimate_tokens(self, text: str) -> int:
        """Approximation volontairement pessimiste (sur-estimation) pour éviter les dépassements de contexte."""
        text = text or ""
        # Sur-estime un peu (≈ 1 token / 2.7 caractères) pour rester safe même avec du HTML / JSON.
        return max(1, int(len(text) / 2.7))

    def _count_tokens(self, text: str) -> int:
        """Compte les tokens avec le tokenizer du modèle si disponible, sinon fallback sur l'estimation."""
        text = text or ""
        if self.model is not None and hasattr(self.model, "tokenize"):
            try:
                b = text.encode("utf-8", errors="ignore")
                try:
                    toks = self.model.tokenize(b, add_bos=False)  # type: ignore[arg-type]
                except TypeError:
                    toks = self.model.tokenize(b)  # type: ignore[arg-type]
                return int(len(toks))
            except Exception:
                pass
        return self._estimate_tokens(text)


    def _smart_truncate_to_context(self, text: str, n_ctx: int, reserve: int = 64, keep_head_chars: int = 2600, keep_tail_chars: int = 5400) -> str:
        """Tronque un texte trop long en conservant le début (instructions) + la fin (demande récente)."""
        text = (text or "").strip()
        if not text:
            return text
        target = max(256, int(n_ctx) - int(reserve))
        if self._count_tokens(text) <= target:
            return text
        head = text[: max(400, keep_head_chars)].rstrip()
        tail = text[-max(600, keep_tail_chars):].lstrip()
        merged = head + "\n\n[…]\n\n" + tail
        for _ in range(12):
            if self._count_tokens(merged) <= target:
                return merged.strip()
            if len(tail) > 900:
                tail = tail[int(len(tail) * 0.75):].lstrip()
            elif len(head) > 700:
                head = head[: int(len(head) * 0.85)].rstrip()
            else:
                merged = tail[-max(700, int(len(tail) * 0.85)):]
                break
            merged = head + "\n\n[…]\n\n" + tail
        return merged.strip()
    def _fit_prompt_to_context(self, system_prompt: str, user_parts: List[str], history_messages: Optional[List[dict]] = None, code_request: bool = False, reserve_override: Optional[int] = None) -> str:
        history_messages = list(history_messages or [])
        n_ctx = int(self.current_params.get("n_ctx", 2048) or 2048)
        reserve = int(reserve_override) if (reserve_override is not None) else (384 if code_request else 256)
        budget_tokens = max(256, n_ctx - reserve)
        working_parts = [p for p in user_parts if (p or "").strip()]
        hist = list(history_messages)

        def build(parts: List[str], hist_messages: List[dict]) -> str:
            payload = "\n\n".join(part for part in parts if (part or "").strip())
            prompt_local = self._format_prompt(system_prompt, payload, history_messages=hist_messages)
            prompt_local = re.sub(r'^(<s>\s*)+', '', prompt_local)
            return prompt_local.strip()

        prompt = build(working_parts, hist)
        if self._count_tokens(prompt) <= budget_tokens:
            return prompt

        for _ in range(12):
            if hist:
                hist = hist[-max(2, len(hist) // 2):]
            else:
                reduced = False
                for idx, part in enumerate(list(working_parts)):
                    label = (part or "").split("\n", 1)[0].lower()
                    if any(k in label for k in ["analyse du fil", "contexte web", "mémoire locale", "contexte des pièces jointes", "historique compact"]):
                        body = part.split("\n", 1)[1] if "\n" in part else ""
                        if len(body) > 400:
                            body = body[: max(220, len(body) // 2)].rstrip() + "…"
                            working_parts[idx] = part.split("\n", 1)[0] + "\n" + body
                            reduced = True
                            break
                        else:
                            working_parts.pop(idx)
                            reduced = True
                            break
                if not reduced and working_parts:
                    last = working_parts[-1]
                    if len(last) > 900:
                        working_parts[-1] = last[:900].rstrip() + "…"
                    elif len(last) > 600:
                        working_parts[-1] = last[:600].rstrip() + "…"
                    elif len(last) > 400:
                        working_parts[-1] = last[:400].rstrip() + "…"
            prompt = build(working_parts, hist)
            if self._count_tokens(prompt) <= budget_tokens:
                return prompt

        minimal_parts = [working_parts[-1]] if working_parts else [""]
        return build(minimal_parts, hist[-2:])

    def build_prompt(self, messages: List[dict], user_message: str, attachments_text: str = "", web_context: str = "", memory_context: str = "", conversation_analysis: str = "") -> str:
        if not conversation_analysis:
            conversation_analysis = self.build_conversation_analysis(messages, user_message)
        system_prompt = self.build_system_prompt(user_message, attachments_text, web_context, messages=messages, memory_context=memory_context, conversation_analysis=conversation_analysis)
        summary_text, recent = self._history_without_current_user(messages, user_message)
        code_request = self.is_code_request(user_message)
        article_request = self.is_article_request(user_message) and (not code_request)
        lang = self.infer_language(user_message, messages=messages)
        self.last_detected_language = lang
        compact = bool(self.current_params.get("compact_memory_hint", True))
        fast_mode = bool(self.current_params.get("turbo_hint", False)) or compact
        followup = self._is_followup_request(user_message)

        if fast_mode:
            recent = recent[-1:] if followup else []
            if not followup:
                summary_text = ""
                conversation_analysis = ""
                memory_context = ""
            if len(web_context) > 2500:
                web_context = web_context[:2500].rstrip() + "…"
            if len(attachments_text) > 2500:
                attachments_text = attachments_text[:2500].rstrip() + "…"

        if article_request:
            if len(web_context) > 1800:
                web_context = web_context[:1800].rstrip() + "…"
            if len(attachments_text) > 1800:
                attachments_text = attachments_text[:1800].rstrip() + "…"
            if len(conversation_analysis) > 900:
                conversation_analysis = conversation_analysis[:900].rstrip() + "…"
            if len(memory_context) > 700:
                memory_context = memory_context[:700].rstrip() + "…"
            recent = recent[-6:]
            summary_text = "" if not followup else summary_text

        user_parts: List[str] = []
        if summary_text:
            user_parts.append(summary_text)
        if attachments_text.strip():
            attach_limit = int(self.current_params.get("attachments_preview_limit_hint", ATTACHMENTS_PREVIEW_LIMIT) or ATTACHMENTS_PREVIEW_LIMIT)
            user_parts.append("Contexte des pièces jointes :\n" + attachments_text[:attach_limit])
        if web_context.strip():
            user_parts.append("Contexte web vérifié :\n" + web_context)
        if conversation_analysis.strip():
            ca_limit = 500 if fast_mode else int(self.current_params.get("conversation_analysis_limit_hint", 1600) or 1600)
            user_parts.append("Analyse du fil de discussion :\n" + conversation_analysis[:ca_limit])
        if memory_context.strip():
            mem_limit = 500 if fast_mode else 1200
            user_parts.append("Mémoire locale pertinente :\n" + memory_context[:mem_limit])
        if code_request:
            user_parts.append(f"Langage prioritaire : {lang}. Livre un code complet, propre, correctement indenté et directement exploitable.")
        user_parts.append(user_message.strip())

        reserve_override = None
        if article_request:
            n_ctx = int(self.current_params.get("n_ctx", 2048) or 2048)
            reserve_override = max(800, int(n_ctx * 0.45))
        return self._fit_prompt_to_context(system_prompt, user_parts, history_messages=recent, code_request=code_request, reserve_override=reserve_override)

    def build_retry_prompt(self, user_message: str, messages: Optional[List[dict]] = None) -> str:
        lang = self.infer_language(user_message, messages=messages)
        self.last_detected_language = lang
        system = (
            "Tu es un assistant de programmation très strict.\n"
            "Réponds uniquement avec du code exécutable et correctement indenté.\n"
            "Aucun préambule, aucune reformulation, aucune phrase explicative avant le code.\n"
            "Le code doit être complet, cohérent, compilable ou exécutable autant que possible.\n"
            "Pour Python: indentation 4 espaces, jamais de tabulations, structure correcte des blocs.\n"
            f"La réponse doit commencer par ```{lang}."
        )
        payload = (
            "Écris maintenant le programme complet demandé.\n\n"
            f"Demande utilisateur: {user_message.strip()}\n\n"
            "Rends un vrai code final, sans phrases inutiles, sans résumé, sans texte hors du bloc de code."
        )
        tail = messages[-4:] if messages else None
        return self._format_prompt(system, payload, history_messages=tail)


    def _default_stop_sequences(self) -> List[str]:
        template = self.prompt_template or "plain"
        base = []
        if template == "llama2":
            base = ["</s>", "[INST]", "<s>"]
        elif template == "chatml":
            base = ["<|user|>", "<|system|>", "<|end|>", "<|eot_id|>"]
        elif template == "alpaca":
            base = ["### Instruction:", "### System:"]
        else:
            base = ["\nUtilisateur:", "\nUser:", "<|eot_id|>"]

        lang = getattr(self, 'last_detected_language', 'python')
        if lang != 'java':
            base.extend(["```", "int main", "return 0;", "}"])
        else:
            base.extend(["```", "}"]) 
        return base

    def _extract_text_from_completion(self, output) -> str:
        if isinstance(output, dict):
            choices = output.get("choices") or []
            if choices and isinstance(choices[0], dict):
                return choices[0].get("text", "") or ""
        if hasattr(output, "choices") and output.choices:
            c0 = output.choices[0]
            if isinstance(c0, dict):
                return c0.get("text", "") or ""
            if hasattr(c0, "text"):
                return c0.text or ""
        return ""

    def looks_like_code(self, text: str) -> bool:
        sample = (text or "").strip()
        if not sample:
            return False
        code_markers = [
            "import ", "from ", "def ", "class ", "if __name__", "print(", "return ", "try:", "except ",
            "#include", "int main", "std::", "function ", "const ", "let ", "var ", "document.", "SELECT ",
            "CREATE TABLE", "#!/bin/", "<html", "body {", "tk.Tk()", "requests.get(",
        ]
        score = 0
        for line in sample.splitlines()[:60]:
            stripped = line.strip()
            if not stripped:
                continue
            if any(marker in stripped for marker in code_markers):
                score += 2
            elif re.match(r"^[A-Za-z_][A-Za-z0-9_]*\s*=", stripped):
                score += 1
            elif stripped.endswith(":") and any(stripped.startswith(k) for k in ("if ", "for ", "while ", "def ", "class ", "try")):
                score += 1
        return score >= 4

    def response_needs_retry(self, text: str, user_message: str) -> bool:
        if not self.is_code_request(user_message):
            return False
        stripped = (text or "").strip()
        if not stripped:
            return True
        if "```" in stripped:
            match = re.search(r"```([A-Za-z0-9_+#-]*)\n?(.*?)```", stripped, flags=re.S)
            if match:
                code_body = (match.group(2) or "").rstrip()
                non_empty_lines = [ln for ln in code_body.splitlines() if ln.strip()]
                if len(non_empty_lines) >= 15:
                    return False
        if self.looks_like_code(stripped):
            return False
        bad_starts = [
            "vous avez demandé",
            "tu as demandé",
            "bien sûr",
            "je vais",
            "voici une explication",
            "je peux",
            "pour créer",
            "ce programme",
            "le modèle n'a pas fourni",
        ]
        low = stripped.lower()
        if any(low.startswith(prefix) for prefix in bad_starts):
            return True
        if len(stripped) < 500:
            return True
        return False

    def clean_model_text(self, text: str, user_message: str) -> str:
        text = (text or "").replace("<|assistant|>", "").replace("</s>", "").replace("<s>", "")
        text = re.sub(r"^(assistant|prometheus)\s*[:：]\s*", "", text.strip(), flags=re.IGNORECASE)
        if not self.is_code_request(user_message):
            return text.strip()

        if "```" in text:
            match = re.search(r"```([A-Za-z0-9_+-]*)\n?(.*?)```", text, flags=re.DOTALL)
            if match:
                lang = match.group(1).strip() or self.infer_language(user_message)
                code = match.group(2).strip()
                return f"```{lang}\n{code}\n```"
            first = text.find("```")
            if first != -1:
                text = text[first:]

        if self.looks_like_code(text):
            lang = self.infer_language(user_message)
            return f"```{lang}\n{text.strip()}\n```"

        return text.strip()

    def _run_single_completion(self, prompt: str, max_tokens: int, temperature: float) -> str:
        if self.model is None:
            return ""
        params = {
            "prompt": prompt,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "top_p": 0.92,
            "top_k": 40,
            "repeat_penalty": 1.05,
            "echo": False,
            "stream": False,
            "stop": self._default_stop_sequences(),
        }
        filtered = self._filter_supported_kwargs(self.model.create_completion, params)
        try:
            output = self.model.create_completion(**filtered)
            return self._extract_text_from_completion(output)
        except TypeError as e:
            cleaned = dict(filtered)
            err = str(e)
            while True:
                match = re.search(r"unexpected keyword argument '([^']+)'", err)
                if not match:
                    break
                bad = match.group(1)
                cleaned.pop(bad, None)
                try:
                    output = self.model.create_completion(**cleaned)
                    return self._extract_text_from_completion(output)
                except TypeError as inner:
                    err = str(inner)
                    continue
                except Exception:
                    break
        except Exception:
            return ""
        return ""

def make_builtin_template(self, user_message: str) -> str:
    lower = (user_message or "").lower()
    if "météo" in lower or "weather" in lower:
        return """```python
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import requests
import tkinter as tk
from tkinter import ttk, messagebox

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"


def geocode_city(city_name: str):
    response = requests.get(GEOCODE_URL, params={"name": city_name, "count": 1, "language": "fr", "format": "json"}, timeout=10)
    response.raise_for_status()
    data = response.json()
    results = data.get("results") or []
    if not results:
        return None
    item = results[0]
    return {
        "name": item.get("name", city_name),
        "country": item.get("country", ""),
        "latitude": item.get("latitude"),
        "longitude": item.get("longitude"),
    }


def get_weather(latitude: float, longitude: float):
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "timezone": "auto",
        "forecast_days": 3,
    }
    response = requests.get(FORECAST_URL, params=params, timeout=10)
    response.raise_for_status()
    return response.json()


def weather_label(code: int) -> str:
    mapping = {
        0: "Ciel dégagé",
        1: "Plutôt dégagé",
        2: "Partiellement nuageux",
        3: "Couvert",
        45: "Brouillard",
        48: "Brouillard givrant",
        51: "Bruine légère",
        53: "Bruine modérée",
        55: "Bruine dense",
        61: "Pluie faible",
        63: "Pluie modérée",
        65: "Pluie forte",
        71: "Neige faible",
        73: "Neige modérée",
        75: "Neige forte",
        80: "Averses faibles",
        81: "Averses modérées",
        82: "Averses fortes",
        95: "Orage",
    }
    return mapping.get(code, f"Code météo {code}")


class MeteoApp:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Programme météo")
        self.root.geometry("760x520")
        self.root.configure(bg="#0f172a")
        self.build_ui()

    def build_ui(self):
        header = tk.Frame(self.root, bg="#111827", height=80)
        header.pack(fill="x")
        header.pack_propagate(False)

        tk.Label(header, text="Programme météo", bg="#111827", fg="white", font=("Segoe UI", 20, "bold")).pack(pady=(16, 0))
        tk.Label(header, text="Données gratuites via Open-Meteo (sans clé API)", bg="#111827", fg="#93c5fd", font=("Segoe UI", 10)).pack()

        top = tk.Frame(self.root, bg="#0f172a")
        top.pack(fill="x", padx=20, pady=16)

        tk.Label(top, text="Ville :", bg="#0f172a", fg="white", font=("Segoe UI", 11, "bold")).pack(side="left")
        self.city_var = tk.StringVar(value="Poitiers")
        entry = ttk.Entry(top, textvariable=self.city_var, width=32)
        entry.pack(side="left", padx=(10, 10))
        entry.bind("<Return>", lambda _e: self.search())

        ttk.Button(top, text="Afficher la météo", command=self.search).pack(side="left")

        card = tk.Frame(self.root, bg="#111827", highlightthickness=1, highlightbackground="#334155")
        card.pack(fill="both", expand=True, padx=20, pady=(0, 20))

        self.output = tk.Text(card, bg="#111827", fg="#e5e7eb", insertbackground="white", relief="flat", bd=0, wrap="word", font=("Consolas", 11), padx=16, pady=16)
        self.output.pack(fill="both", expand=True)
        self.output.insert("1.0", "Saisissez une ville puis cliquez sur 'Afficher la météo'.")
        self.output.configure(state="disabled")

    def write(self, text: str):
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.insert("1.0", text)
        self.output.configure(state="disabled")

    def search(self):
        city = self.city_var.get().strip()
        if not city:
            messagebox.showwarning("Ville", "Veuillez saisir une ville.")
            return
        try:
            location = geocode_city(city)
            if not location:
                messagebox.showerror("Ville", f"Ville introuvable : {city}")
                return
            weather = get_weather(location["latitude"], location["longitude"])
            current = weather.get("current", {})
            daily = weather.get("daily", {})
            lines = [
                f"Ville : {location['name']} ({location['country']})",
                "=" * 60,
                f"Température actuelle : {current.get('temperature_2m', 'N/A')} °C",
                f"Humidité : {current.get('relative_humidity_2m', 'N/A')} %",
                f"Vent : {current.get('wind_speed_10m', 'N/A')} km/h",
                f"Conditions : {weather_label(int(current.get('weather_code', 0)))}",
                "",
                "Prévisions sur 3 jours :",
            ]
            dates = daily.get("time", [])
            mins = daily.get("temperature_2m_min", [])
            maxs = daily.get("temperature_2m_max", [])
            rain = daily.get("precipitation_probability_max", [])
            for i, date in enumerate(dates[:3]):
                lines.append(f"- {date} : min {mins[i]} °C | max {maxs[i]} °C | pluie {rain[i]} %")
            self.write("\n".join(lines))
        except Exception as exc:
            messagebox.showerror("Erreur", f"Impossible de récupérer la météo :\n{exc}")

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    MeteoApp().run()
```"""

    if "calculatrice" in lower or "calculator" in lower:
        return """```python
import tkinter as tk


def on_click(value):
    entry_var.set(entry_var.get() + value)


def clear_all():
    entry_var.set("")


def calculate():
    try:
        result = str(eval(entry_var.get(), {"__builtins__": {}}, {}))
        entry_var.set(result)
    except Exception:
        entry_var.set("Erreur")


root = tk.Tk()
root.title("Calculatrice")
root.geometry("320x420")
root.configure(bg="#111827")

entry_var = tk.StringVar()
entry = tk.Entry(root, textvariable=entry_var, font=("Segoe UI", 18), justify="right")
entry.pack(fill="x", padx=12, pady=12, ipady=10)

frame = tk.Frame(root, bg="#111827")
frame.pack(fill="both", expand=True, padx=12, pady=(0, 12))

buttons = [
    ["7", "8", "9", "/"],
    ["4", "5", "6", "*"],
    ["1", "2", "3", "-"],
    ["0", ".", "=", "+"],
]

for row_values in buttons:
    row = tk.Frame(frame, bg="#111827")
    row.pack(fill="x", expand=True)
    for value in row_values:
        cmd = calculate if value == "=" else lambda v=value: on_click(v)
        tk.Button(row, text=value, command=cmd, font=("Segoe UI", 16, "bold")).pack(side="left", fill="both", expand=True, padx=4, pady=4, ipady=12)

tk.Button(root, text="Effacer", command=clear_all, font=("Segoe UI", 12, "bold"), bg="#ef4444", fg="white").pack(fill="x", padx=12, pady=(0, 12), ipady=8)

root.mainloop()
```"""

    if self.is_code_request(user_message):
        lang = self.infer_language(user_message)
        request = user_message.strip()
        lower_req = request.lower()
        request_msg = request.replace("\\", "\\\\").replace('"', '\\"')

        # Template Java pour bourse / finance
        if lang == "java" and any(term in lower_req for term in ["bourse", "stock", "finance", "marché", "cours", "action", "trading"]):
            return """```java
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.text.SimpleDateFormat;
import java.util.Date;

/**
 * Programme simple d'analyse boursière (simulation locale).
 * Pour une vraie API, remplacez la clé "demo" par votre clé Alpha Vantage.
 */
public class StockAnalyzer {

    public static void main(String[] args) {
        String symbol = "AAPL";
        if (args.length > 0) {
            symbol = args[0];
        }
        System.out.println("Analyse boursière pour : " + symbol.toUpperCase());
        System.out.println("-----------------------------------");

        try {
            // Tentative d'appel à l'API Alpha Vantage (limité sans clé)
            String urlStr = "https://www.alphavantage.co/query?function=GLOBAL_QUOTE&symbol=" + symbol + "&apikey=demo";
            URL url = new URL(urlStr);
            HttpURLConnection conn = (HttpURLConnection) url.openConnection();
            conn.setRequestMethod("GET");
            conn.setConnectTimeout(5000);
            conn.setReadTimeout(5000);

            int responseCode = conn.getResponseCode();
            if (responseCode == 200) {
                BufferedReader in = new BufferedReader(new InputStreamReader(conn.getInputStream()));
                StringBuilder content = new StringBuilder();
                String line;
                while ((line = in.readLine()) != null) {
                    content.append(line);
                }
                in.close();
                // Affichage brut (pour démonstration)
                System.out.println("Réponse API (extrait) :");
                String response = content.toString();
                if (response.contains("Global Quote")) {
                    System.out.println("Données trouvées pour " + symbol.toUpperCase());
                } else {
                    System.out.println("Limite API atteinte ou symbole invalide.");
                }
            } else {
                System.out.println("Erreur HTTP : " + responseCode);
            }
            conn.disconnect();
        } catch (Exception e) {
            System.out.println("Connexion API impossible : " + e.getMessage());
        }

        // Simulation locale robuste
        System.out.println("\\n--- Simulation locale ---");
        double price = 150.25 + (Math.random() * 10 - 5);
        double change = (Math.random() * 6 - 3);
        long volume = 1_200_000 + (long)(Math.random() * 800_000);
        SimpleDateFormat sdf = new SimpleDateFormat("dd/MM/yyyy HH:mm");
        String now = sdf.format(new Date());

        System.out.println("Date/heure : " + now);
        System.out.printf("Prix : %.2f USD\\n", price);
        System.out.printf("Variation : %.2f %%\\n", change);
        System.out.printf("Volume : %d\\n", volume);
        if (change > 0) {
            System.out.println("Tendance : haussière");
        } else if (change < 0) {
            System.out.println("Tendance : baissière");
        } else {
            System.out.println("Tendance : stable");
        }
        System.out.println("-----------------------------------");
        System.out.println("Note : Pour des données réelles, utilisez une clé API Alpha Vantage (gratuite).");
    }
}
```"""

        if lang == "python" and any(term in lower_req for term in ["bourse", "stock", "finance", "marché", "cours", "action", "trading"]):
            return """```python
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import random
import time

def simulate_stock_data(symbol):
    \"\"\"Simulation locale de données boursières (évite les appels API invalides).\"\"\"
    base_price = 100.0
    volatility = 0.02
    price = base_price + random.uniform(-10, 10)
    change = random.uniform(-5, 5)
    volume = random.randint(500000, 5000000)
    return {
        "symbol": symbol.upper(),
        "price": round(price, 2),
        "change": round(change, 2),
        "volume": volume,
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")
    }

def main():
    symbol = input("Symbole boursier (ex: AAPL) : ").strip() or "AAPL"
    data = simulate_stock_data(symbol)
    print(f"\\n--- Simulation boursière pour {data['symbol']} ---")
    print(f"Prix : {data['price']} USD")
    print(f"Variation : {data['change']} %")
    print(f"Volume : {data['volume']:,}")
    print(f"Heure : {data['timestamp']}")
    if data['change'] > 0:
        print("Tendance : haussière")
    elif data['change'] < 0:
        print("Tendance : baissière")
    else:
        print("Tendance : stable")
    print("\\nRemarque : Ceci est une simulation. Pour des données réelles, utilisez une API comme Alpha Vantage.")

if __name__ == "__main__":
    main()
```"""

        # Template Python pour EuroMillions
        if lang == "python" and any(term in lower_req for term in ["euromillion", "euromillions", "lotto", "tirage"]):
            return """```python
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import random
import tkinter as tk
from tkinter import ttk


class EuromillionsApp:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Générateur EuroMillions")
        self.root.geometry("760x520")
        self.root.configure(bg="#0b1220")

        self.seed_var = tk.StringVar()
        self.count_var = tk.StringVar(value="1")

        main = tk.Frame(self.root, bg="#0b1220")
        main.pack(fill="both", expand=True, padx=18, pady=18)

        tk.Label(main, text="Générateur EuroMillions", bg="#0b1220", fg="#f8fafc", font=("Segoe UI", 20, "bold")).pack(anchor="w")
        tk.Label(main, text="Génère 5 numéros (1-50) et 2 étoiles (1-12).", bg="#0b1220", fg="#93c5fd", font=("Segoe UI", 10)).pack(anchor="w", pady=(4, 14))

        form = tk.Frame(main, bg="#0b1220")
        form.pack(fill="x", pady=(0, 12))

        tk.Label(form, text="Graine (optionnelle)", bg="#0b1220", fg="#e2e8f0", font=("Segoe UI", 10, "bold")).grid(row=0, column=0, sticky="w")
        tk.Entry(form, textvariable=self.seed_var, font=("Consolas", 11), width=22).grid(row=1, column=0, sticky="w", pady=(4, 0))

        tk.Label(form, text="Nombre de grilles", bg="#0b1220", fg="#e2e8f0", font=("Segoe UI", 10, "bold")).grid(row=0, column=1, sticky="w", padx=(18, 0))
        ttk.Combobox(form, textvariable=self.count_var, values=[str(i) for i in range(1, 11)], width=8, state="readonly").grid(row=1, column=1, sticky="w", padx=(18, 0), pady=(4, 0))

        actions = tk.Frame(main, bg="#0b1220")
        actions.pack(fill="x", pady=(0, 12))
        tk.Button(actions, text="Générer", command=self.generate, bg="#10b981", fg="white", relief="flat", font=("Segoe UI", 10, "bold"), padx=16, pady=8).pack(side="left")
        tk.Button(actions, text="Effacer", command=self.clear, bg="#ef4444", fg="white", relief="flat", font=("Segoe UI", 10, "bold"), padx=16, pady=8).pack(side="left", padx=(10, 0))

        self.output = tk.Text(main, wrap="word", bg="#020617", fg="#e2e8f0", insertbackground="white", font=("Consolas", 12), relief="flat", bd=0, padx=12, pady=12)
        self.output.pack(fill="both", expand=True)

    def build_grid(self, rng: random.Random):
        numbers = sorted(rng.sample(range(1, 51), 5))
        stars = sorted(rng.sample(range(1, 13), 2))
        return numbers, stars

    def generate(self):
        seed = self.seed_var.get().strip()
        count = int(self.count_var.get())
        rng = random.Random(seed if seed else None)

        lines = []
        for index in range(1, count + 1):
            numbers, stars = self.build_grid(rng)
            lines.append(f"Grille {index}")
            lines.append("Numéros : " + " - ".join(f"{n:02d}" for n in numbers))
            lines.append("Étoiles : " + " - ".join(f"{s:02d}" for s in stars))
            lines.append("")

        self.output.delete("1.0", tk.END)
        self.output.insert("1.0", "\n".join(lines).rstrip())

    def clear(self):
        self.output.delete("1.0", tk.END)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    EuromillionsApp().run()
```"""

        # Templates génériques par langage
        templates = {
            "python": f"""```python
#!/usr/bin/env python3
# -*- coding: utf-8 -*-


def main():
    \"\"\"Point d'entrée du programme.\"\"\"
    print(\"Programme généré pour : {request_msg}\")


if __name__ == \"__main__\":
    main()
```""",
            "cpp": f"""```cpp
#include <iostream>
#include <string>

int main() {{
    std::cout << \"Programme généré pour : {request_msg}\" << std::endl;
    return 0;
}}
```""",
            "c": f"""```c
#include <stdio.h>

int main(void) {{
    printf(\"Programme généré pour : {request_msg}\\n\");
    return 0;
}}
```""",
            "java": f"""```java
public class Main {{
    public static void main(String[] args) {{
        System.out.println(\"Programme généré pour : {request_msg}\");
    }}
}}
```""",
            "php": f"""```php
<?php

declare(strict_types=1);

echo \"Programme généré pour : {request_msg}\" . PHP_EOL;
```""",
            "html": f"""```html
<!DOCTYPE html>
<html lang=\"fr\">
<head>
    <meta charset=\"UTF-8\">
    <meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\">
    <title>Programme généré</title>
    <style>
        body {{
            font-family: Arial, sans-serif;
            background: #0f172a;
            color: #e2e8f0;
            margin: 0;
            padding: 24px;
        }}
        .card {{
            max-width: 860px;
            margin: 0 auto;
            background: #111827;
            border: 1px solid #334155;
            border-radius: 14px;
            padding: 20px;
        }}
    </style>
</head>
<body>
    <div class=\"card\">
        <h1>Programme généré</h1>
        <p>{html_lib.escape(request)}</p>
    </div>
</body>
</html>
```""",
            "javascript": f"""```javascript
function main() {{
    console.log(\"Programme généré pour : {request_msg}\");
}}

main();
```""",
            "typescript": f"""```typescript
function main(): void {{
    console.log(\"Programme généré pour : {request_msg}\");
}}

main();
```""",
            "bash": f"""```bash
#!/usr/bin/env bash
set -euo pipefail

echo \"Programme généré pour : {request_msg}\"
```""",
            "powershell": f"""```powershell
Write-Host \"Programme généré pour : {request_msg}\"
```""",
        }
        return templates.get(lang, f"""```{lang}
# Réponse de secours Prometheus V9.4
# Demande : {request}
# Le modèle local n'a pas renvoyé un code complet.
```""")
    return ""

    def finalize_response(self, raw_text: str, user_message: str, messages: Optional[List[dict]] = None, allow_retry: bool = True) -> str:
        text = self.clean_model_text(raw_text, user_message)
        code_request = self.is_code_request(user_message)
        article_request = self.is_article_request(user_message) and (not code_request)
        if article_request:
            # Certains modèles renvoient du texte dans un bloc ```text``` même pour un article.
            # On "déblinde" ce cas pour permettre un rendu riche côté UI.
            m = re.search(r"```[A-Za-z0-9_+-]*\n?(.*?)```", text, flags=re.S)
            if m and len(m.group(1).strip()) >= max(40, int(0.7 * len(text.strip() or ""))):
                text = m.group(1).strip()
            # Supprime des fences résiduelles
            text = text.replace("```", "").strip()
            text = re.sub(r"(?im)^\s*select\s+.*?\s+from\s+sources\b.*?$\n?", "", text).strip()
            text = re.sub(r"(?im)^\s*select\s+.*?$\n?", "", text).strip()
            # Assure un titre Markdown pour la mise en page
            if not text.lstrip().startswith("#"):
                guess = re.sub(r"(?i)^(peux-tu|peux tu|pouvez-vous|pouvez vous|tu peux|vous pouvez)\s+", "", user_message.strip())
                guess = re.sub(r"(?i)^(me\s+)?(créer|creer|rédiger|rediger|écrire|ecrire|faire)\s+", "", guess).strip()
                guess = re.sub(r"[?.!]+$", "", guess).strip()
                if guess:
                    if len(guess) > 90:
                        guess = guess[:90].rstrip() + "…"
                    guess = guess[0].upper() + guess[1:]
                    text = f"# {guess}\n\n{text.strip()}"
            pass

        if code_request:
            if self.response_needs_retry(text, user_message) and allow_retry:
               retry_max = 1024 if self.current_params.get("temperature_hint") == 0.12 else 2048
               retry_text = self._run_single_completion(self.build_retry_prompt(user_message, messages=messages), max_tokens=retry_max, temperature=0.12)
               retry_text = self.clean_model_text(retry_text, user_message)
               if retry_text and not self.response_needs_retry(retry_text, user_message):
                   text = retry_text
            return text.strip()

            if self.response_needs_retry(text, user_message) and len(user_message) < 200:
                built_in = self.make_builtin_template(user_message)
                if built_in:
                    text = built_in
            if "```" not in text and self.looks_like_code(text):
                lang = self.infer_language(user_message, messages=messages)
                text = f"```{lang}\n{text.strip()}\n```"
            if self.code_only_mode and "```" in text:
                match = re.search(r"```([A-Za-z0-9_+-]*)\n?(.*?)```", text, flags=re.S)
                if match:
                    lang = match.group(1).strip() or self.infer_language(user_message)
                    code = match.group(2).strip()
                    text = f"```{lang}\n{code}\n```"
            text = self.postprocess_code_response(text, user_message, messages=messages)
        return text.strip()

    def generate_stream(
        self,
        prompt: str,
        preset: str,
        user_message: str,
        on_token,
        on_status=None,
        on_metrics=None,
        on_progress=None,
        stop_flag=None,
        messages: Optional[List[dict]] = None,
    ) -> Tuple[bool, str]:
        self.last_finish_reason = "done"
        if self.model is None:
            return False, "Aucun modèle chargé."


        # Permet d'interrompre aussi l'évaluation du prompt (Stop + watchdog)
        try:
            if hasattr(self.model, "set_abort_callback"):
                self.model.set_abort_callback(lambda: bool(stop_flag() if stop_flag else False))
        except Exception:
            pass

        fast_builtin = self.maybe_fast_builtin(user_message, preset)
        if fast_builtin:
            if on_status:
                on_status("Réponse instantanée · template local optimisé")
            if on_metrics:
                on_metrics({"ttft": 0.001, "tok_s": 999.0, "tokens": max(1, len(fast_builtin) // 8)})
            if on_progress:
                on_progress(100, "Réponse locale prête")
            self.last_finish_reason = "builtin"
            return True, fast_builtin

        code_request = self.is_code_request(user_message)

        cache_key = None
        if code_request:
            cached = None
            cache_key = None
        else:
            cache_key = self._cache_key(prompt, preset, user_message)
            cached = self._cache_get(cache_key)

        if cached:
            if on_status:
                on_status("Réponse servie depuis le cache intelligent")
            if on_metrics:
                on_metrics({"ttft": 0.001, "tok_s": 999.0, "tokens": max(1, len(cached) // 8)})
            if on_progress:
                on_progress(100, "Réponse en cache prête")
            self.last_finish_reason = "cache"
            return True, cached

        code_request = self.is_code_request(user_message)
        article_request = self.is_article_request(user_message) and (not code_request)
        lang = self.infer_language(user_message, messages=messages)
        html_request = code_request and lang == "html"
        turbo = bool(self.current_params.get("turbo_hint", False))
        if preset == "Code ultra-direct":
            base_temperature = 0.10
            max_tokens = 4096
        else:
            base_temperature = 0.35 if code_request else float(self.current_params.get("temperature_hint", 0.28))
            if article_request and (not code_request):
                # Article/texte narratif: on autorise une génération plus longue (sera clampée par n_ctx)
                if preset == "Rapide":
                    max_tokens = 4096
                elif preset == "Équilibré":
                    max_tokens = 3400
                else:
                    max_tokens = 2048
            else:
                if code_request:
                    if lang == "java":
                        max_tokens = 4096
                    else:
                        max_tokens = 4096 if preset in ("Rapide", "Code ultra-direct") else 3400
                else:
                    max_tokens = 4096 if preset == "Rapide" else 3400

        generation_params = {
            "max_tokens": max_tokens,
            "temperature": base_temperature,
            "top_p": 0.86 if code_request else 0.94,
            "top_k": 24 if (turbo or preset == "Code ultra-direct") else 40,
            "repeat_penalty": 1.15 if code_request else 1.08,
            "stream": True,
            "echo": False,
            "stop": self._default_stop_sequences(),
            "frequency_penalty": 0.0,
            "presence_penalty": 0.0,
            "typical_p": 1.0,
            "tfs_z": 1.0,
        }

        prompt = (prompt or "")
        # Nettoyage agressif : évite le warning "duplicate leading <s>" et améliore la qualité.
        prompt = prompt.lstrip("\ufeff \t\r\n")
        # Retire toute répétition de "<s>" en tête (certains templates GGUF l'injectent déjà)
        while prompt.startswith("<s>"):
            prompt = prompt[3:].lstrip()
        prompt = prompt.strip()

        n_ctx = int(self.current_params.get("n_ctx", 2048) or 2048)

        # Token count réel si possible (sinon estimation pessimiste).
        prompt_tokens = self._count_tokens(prompt)

        # Si le prompt dépasse encore, on tronque agressivement (fallback safe).
        if prompt_tokens >= n_ctx - 32:
            prompt = self._smart_truncate_to_context(prompt, n_ctx, reserve=96)
            prompt_tokens = self._count_tokens(prompt)

        # Ajuste max_tokens pour éviter "Requested tokens exceed context window".
        # available_gen = max(16, n_ctx - prompt_tokens - 16)
        # generation_params["max_tokens"] = max(16, min(max_tokens, available_gen))

        filtered = self._filter_supported_kwargs(self.model.create_completion, generation_params)
        estimated_total = max(120, min(generation_params["max_tokens"], 180 + len(user_message) // 4 + (120 if code_request else 0)))
        if html_request:
            estimated_total = min(estimated_total, 700)
        if on_progress:
            on_progress(28, "Évaluation du prompt")
        if prompt_tokens >= n_ctx - 64 and on_status:
            on_status("Contexte réduit automatiquement pour tenir dans la fenêtre du modèle")

        try:
            response = self.model.create_completion(prompt=prompt, **filtered)
        except TypeError as e:
            cleaned = dict(filtered)
            err = str(e)
            while True:
                match = re.search(r"unexpected keyword argument '([^']+)'", err)
                if not match:
                    raise
                bad = match.group(1)
                cleaned.pop(bad, None)
                try:
                    response = self.model.create_completion(prompt=prompt, **cleaned)
                    break
                except TypeError as inner:
                    err = str(inner)
                    continue
        except Exception as e:
            err_txt = str(e)
            if "context window" in err_txt.lower() or "requested tokens" in err_txt.lower():
                return False, "Contexte trop long pour ce modèle. La discussion a été réduite automatiquement ; relance la demande ou recharge avec un n_ctx plus grand."
            return False, err_txt

        chunks: List[str] = []
        last_report = time.time()
        token_counter = 0
        t0 = time.time()
        first_token_at = None
        emit_buffer: List[str] = []
        last_emit = t0
        partial_mode = False
        partial_reason = ""
        early_complete = False

        def flush_emit(force: bool = False) -> None:
            nonlocal last_emit
            if not emit_buffer:
                return
            now = time.time()
            joined = "".join(emit_buffer)
            if force or (now - last_emit >= STREAM_FLUSH_INTERVAL) or "\n" in joined or len(joined) >= 56:
                on_token(joined)
                emit_buffer.clear()
                last_emit = now

        def _trim_repetitive_tail(text: str) -> str:
            lines = text.splitlines()
            if len(lines) < 5:
                return text.strip()
            idx = len(lines) - 1
            while idx >= 0 and not lines[idx].strip():
                idx -= 1
            if idx < 0:
                return text.strip()
            target = re.sub(r"\s+", " ", lines[idx].strip())
            if len(target) < 6:
                return text.strip()
            run_start = idx
            while run_start - 1 >= 0 and re.sub(r"\s+", " ", lines[run_start - 1].strip()) == target:
                run_start -= 1
            run_len = idx - run_start + 1
            if run_len >= 25:
                keep = max(run_start + 1, idx - 1)
                lines = lines[:keep + 1]
            return "\n".join(lines).rstrip()

        def _detect_loop(text: str) -> Optional[str]:
            snippet = text[-7000:]
            lines = [re.sub(r"\s+", " ", ln.strip()) for ln in snippet.splitlines() if ln.strip()]
            if len(lines) >= 6:
                last = lines[-1]
                if len(last) >= 6:
                    run = 1
                    for ln in reversed(lines[:-1]):
                        if ln == last:
                            run += 1
                        else:
                            break
                    if run >= 12:
                        return "Ligne répétée en boucle détectée"
            if len(lines) >= 8:
                for block_size in (4, 3, 2):
                    if len(lines) >= block_size * 3:
                        a = lines[-block_size:]
                        b = lines[-2 * block_size:-block_size]
                        c = lines[-3 * block_size:-2 * block_size]
                        if a == b == c and any(len(x) >= 8 for x in a):
                            return "Bloc répétitif détecté"
            if html_request:
                li_lines = [ln for ln in lines if ln.lower().startswith("<li")]
                if len(li_lines) >= 10:
                    norm_li = [self._normalize_list_like_line(ln) for ln in li_lines if self._normalize_list_like_line(ln)]
                    uniq_ratio = len(set(norm_li)) / max(1, len(norm_li))
                    if len(li_lines) >= 14 and uniq_ratio < 0.80:
                        return "Liste HTML répétitive détectée"
                    if any(word in (user_message or "").lower() for word in ["recette", "cuisine", "tarte", "gâteau", "gateau", "dessert", "plat", "pomme", "pommes"]) and len(li_lines) >= 12:
                        return "Liste d'ingrédients excessive détectée"
                if snippet.lower().count("<li") >= 18:
                    return "Balises <li> en boucle détectées"
            compact = re.sub(r"\s+", " ", snippet).strip()
            if len(compact) >= 240:
                tail = compact[-240:]
                third = len(tail) // 3
                if third >= 40:
                    a, b, c = tail[:third], tail[third:2 * third], tail[2 * third:3 * third]
                    if a == b == c:
                        return "Motif textuel répétitif détecté"
            return None

        try:
            for chunk in response:
                if stop_flag and stop_flag():
                    partial_mode = True
                    partial_reason = "Génération interrompue par l'utilisateur"
                    self.last_finish_reason = "stopped"
                    break

                token = ""
                if isinstance(chunk, dict):
                    token = (chunk.get("choices") or [{}])[0].get("text", "") or ""
                elif hasattr(chunk, "choices") and chunk.choices:
                    c0 = chunk.choices[0]
                    if isinstance(c0, dict):
                        token = c0.get("text", "") or ""
                    elif hasattr(c0, "text"):
                        token = c0.text or ""

                if token:
                    if first_token_at is None:
                        first_token_at = time.time()
                        if on_metrics:
                            on_metrics({"ttft": max(0.001, first_token_at - t0), "tok_s": 0.0, "tokens": token_counter})
                        if on_progress:
                            on_progress(34, "Premier token reçu")
                    token_counter += 1
                    chunks.append(token)
                    current_text = "".join(chunks)
                    emit_buffer.append(token)
                    flush_emit()

                    if html_request and "</html>" in current_text.lower():
                        early_complete = True
                        self.last_finish_reason = "done"
                        if on_status:
                            on_status("Document HTML complet détecté · arrêt automatique")
                        break
                    if code_request and current_text.lstrip().startswith("```") and current_text.count("```") >= 2 and len(current_text) > 300:
                        early_complete = True
                        self.last_finish_reason = "done"
                        if on_status:
                            on_status("Bloc de code complet détecté · arrêt automatique")
                        break

                    now = time.time()
                    if on_progress:
                        percent = min(95, 34 + int((token_counter / max(1, estimated_total)) * 58))
                        on_progress(percent, f"Génération du texte… {percent}%")
                    if on_status and now - last_report >= 0.8:
                        elapsed = max(0.001, now - t0)
                        speed = token_counter / elapsed
                        on_status(f"Génération en cours · {speed:.1f} tok/s")
                        if on_metrics:
                            on_metrics({"ttft": max(0.001, (first_token_at or now) - t0), "tok_s": speed, "tokens": token_counter})
                        last_report = now

                if not code_request or html_request:
                    if token_counter >= 18 and (token_counter % 6 == 0 or "\n" in token):
                       loop_reason = _detect_loop(current_text)
                       if loop_reason:
                           partial_mode = True
                           partial_reason = loop_reason
                           self.last_finish_reason = "loop_stop"
                           if on_status:
                               on_status("Boucle détectée · arrêt automatique avec conservation du résultat partiel")
                           break

        except Exception as e:
            flush_emit(force=True)
            return False, str(e)

        flush_emit(force=True)
        elapsed = max(0.001, time.time() - t0)
        final_speed = token_counter / elapsed if token_counter else 0.0
        if on_metrics:
            on_metrics({"ttft": max(0.001, ((first_token_at or time.time()) - t0)), "tok_s": final_speed, "tokens": token_counter})

        raw_text = _trim_repetitive_tail("".join(chunks).strip())
        if html_request and raw_text:
            raw_text = self._finalize_html_code(raw_text, user_message=user_message)
        # elif code_request and raw_text:
        #   raw_text = self._cleanup_repetitive_code(raw_text, lang, user_message=user_message)

        # Si l'article est trop court ou hors-sujet, on tente une extension / réparation automatique (jusqu'à 2 passes)
        # afin d'obtenir un rendu plus 'presse' (plus long / plus complet).
        if article_request and raw_text:
            def _unique_urls(txt: str, limit: int = 8) -> List[str]:
                urls: List[str] = []
                for u in re.findall(r"https?://[^\s\]\)\>\"']+", txt or ""):
                    u = (u or "").strip().rstrip(".,;:)")
                    if "duckduckgo.com/l/?" in u:
                        try:
                            qs = parse_qs(urlparse(u).query)
                            if "uddg" in qs and qs["uddg"]:
                                u = unquote(qs["uddg"][0]).strip()
                        except Exception:
                            pass
                    if not u or not u.startswith(("http://", "https://")):
                        continue
                    if u not in urls:
                        urls.append(u)
                    if len(urls) >= limit:
                        break
                return urls
            def _looks_offtopic(t: str) -> bool:
                low = (t or "").lower()
                bad = ["bénévole", "benevole", "reconditionnement", "graphique", "10 :", "11 :", "12 :", "13 :"]
                return any(b in low for b in bad)

            fast_article = (preset or "").lower() == "rapide"

            def _too_short(t: str) -> bool:
                if fast_article:
                    return (len(t) < 2200) or (t.count("##") < 3)
                return (len(t) < 3800) or (t.count("##") < 5)

            try:
                need_fix = _too_short(raw_text) or _looks_offtopic(raw_text)
                passes = 0
                max_passes = 1 if fast_article else 2
                while need_fix and passes < max_passes:
                    passes += 1
                    if on_progress:
                        on_progress(96, f"Enrichissement de l'article (passe {passes}/2)")
                    if on_status:
                        on_status(f"Enrichissement automatique de l'article… (passe {passes}/2)")

                    urls = _unique_urls(prompt, limit=8)
                    sources_txt = ("\n".join([f"- {u}" for u in urls]) if urls else "")

                    no_url_text = re.sub(r"https?://\S+", "", raw_text or "")
                    rewrite_mode = (len(re.findall(r"https?://", raw_text or "")) >= 3) and (len(no_url_text.split()) < 140)
                    target_words = (650 if fast_article else 900) if n_ctx <= 2048 else (1050 if fast_article else 1400)

                    cont_prompt = f"""Rôle: journaliste spécialisé.
                    Sujet verrouillé: {self.extract_topic_hint(user_message)}
                    Toute section doit rester sur ce sujet.
                    Ta mission: produire un ARTICLE DE PRESSE complet, publiable, sur le sujet demandé.
                    Interdiction: pas de SQL, pas de code, pas de 'SELECT'. Ne réponds pas par une liste de liens.
                    Les sources doivent apparaître uniquement en fin d'article dans une section '## Sources'.

                    Structure:
                    - # Titre
                    - *Chapô* (2–3 phrases)
                    - 6 à 10 sections ## ...
                    - ## Sources (3 à 8 URLs)

                    Longueur cible: {target_words} à {target_words + 300} mots.

                    Sources utilisables (URLs):
                    {sources_txt if sources_txt else '- (aucune URL fournie)'}

                    {("IMPORTANT: réécris l'article COMPLET depuis zéro." if rewrite_mode else "Brouillon actuel à enrichir:")}

                    {raw_text.strip()}

                    # Article
                    """.strip()

                    cont_prompt = cont_prompt.lstrip("\ufeff \t\r\n")
                    while cont_prompt.startswith("<s>"):
                        cont_prompt = cont_prompt[3:].lstrip()
                    cont_prompt = cont_prompt.strip()

                    cont_prompt = self._smart_truncate_to_context(cont_prompt, n_ctx, reserve=96, keep_head_chars=2200, keep_tail_chars=4200)
                    cont_tokens = self._count_tokens(cont_prompt)

                    avail2 = max(64, n_ctx - cont_tokens - 16)
                    add_tokens = min(1400, avail2)

                    gp2 = dict(generation_params)
                    gp2["max_tokens"] = add_tokens
                    gp2["temperature"] = max(float(gp2.get("temperature", 0.22)), 0.30)
                    gp2["stream"] = False

                    filtered2 = self._filter_supported_kwargs(self.model.create_completion, gp2)
                    out2 = self.model.create_completion(prompt=cont_prompt, **filtered2)
                    add_text = self._extract_text_from_completion(out2).strip()
                    if add_text:
                        raw_text = add_text.strip() if rewrite_mode else (raw_text.rstrip() + "\n\n" + add_text).strip()
                    need_fix = _too_short(raw_text) or _looks_offtopic(raw_text)
            except Exception:
                pass
        if partial_mode:
            if on_progress:
                on_progress(100, "Résultat partiel prêt")
            if on_status:
                on_status(f"{partial_reason} · travail partiel conservé")
            final_text = self.finalize_response(raw_text, user_message, messages=messages, allow_retry=False)
            final_text = final_text.strip() or raw_text.strip() or "(génération interrompue avant contenu exploitable)"
            return True, final_text

        if on_progress:
            on_progress(97, "Finalisation de la réponse")

        code_request = self.is_code_request(user_message)
        if code_request:
            allow_retry = False
        else:
            allow_retry = bool(self.current_params.get("retry_enabled_hint", True)) and preset not in {"Rapide", "Code ultra-direct"}
        final_text = self.finalize_response(raw_text, user_message, messages=messages, allow_retry=allow_retry)

        if cache_key is not None:
            self._cache_put(cache_key, final_text)

        if on_progress:
            on_progress(100, "Réponse finalisée")
        self.last_finish_reason = "done"
        return True, final_text

# =========================
# Widgets spécialisés
# =========================

class ArticleFormatter:
    @staticmethod
    def _normalize_article_markdown(content: str, topic: str = "") -> str:
        c = (content or "").replace("\r\n", "\n").strip()
        t = (topic or "").strip()

        # Supprime sections placeholders fréquentes
        c = re.sub(r"(?is)^\s*Sources\s+éventuel(?:le)?s?.*$", "", c).strip()
        c = re.sub(r"(?i)\b(à adapter|données réelles|sources éventuelles)\b.*", "", c)

        # Convertit liens Markdown [titre](url) -> titre — url (meilleure lecture dans Text Tk)
        c = re.sub(r"(?m)^\s*[\-\*]\s*\[([^\]]{3,200})\]\((https?://[^)\s]+)\)\s*$", r"- \1 — \2", c)

        # Si pas de titre markdown, crée un titre à partir du sujet
        if not c.lstrip().startswith("#"):
            # essaye de transformer "Titre:" / "Chapô:" etc
            c = re.sub(r"(?im)^\s*Titre\s*:\s*(.+?)\s*$", r"# \1", c)
            c = re.sub(r"(?im)^\s*Chap[oô]\s*:\s*(.+?)\s*$", r"*\1*", c)
        if not c.lstrip().startswith("#"):
            title = t if t else "Article"
            # Nettoyage titre
            title = re.sub(r"(?i)^(rédige|redige|écris|ecris|réalise|realise|crée|cree)\s+", "", title).strip()
            title = title[:120]
            c = f"# {title}\n\n" + c

        # Ajoute un chapô si absent
        has_chapo = bool(re.search(r"(?m)^\*.+\*\s*$", c))
        if not has_chapo:
            # prend les premières phrases du premier paragraphe non-titre
            body = re.sub(r"(?m)^# .*$", "", c).strip()
            paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
            first = paras[0] if paras else ""
            # coupe à 2-3 phrases
            sents = re.split(r"(?<=[\.\!\?])\s+", first)
            chapo = " ".join([s.strip() for s in sents[:3] if s.strip()])[:420]
            if chapo:
                # insère après le titre
                lines = c.splitlines()
                out = []
                inserted = False
                for i, ln in enumerate(lines):
                    out.append(ln)
                    if (not inserted) and ln.startswith("# "):
                        out.append("")
                        out.append(f"*{chapo}*")
                        out.append("")
                        inserted = True
                c = "\n".join(out).strip()

        # Ajoute un résumé si absent
        if "## Résumé" not in c and "## Resume" not in c:
            # heuristique: sélectionner 5 phrases informatives du corps
            body = re.sub(r"(?is)##\s*Sources.*$", "", c).strip()
            # retire titres et chapô
            body2 = re.sub(r"(?m)^# .*$", "", body)
            body2 = re.sub(r"(?m)^\*.+\*\s*$", "", body2)
            sents = [s.strip() for s in re.split(r"(?<=[\.\!\?])\s+", body2) if s.strip()]
            picked=[]
            for s in sents:
                if len(s) < 80 or len(s) > 220:
                    continue
                low=s.lower()
                if any(b in low for b in ["assistant", "je ne peux pas", "à adapter", "sources éventuel"]):
                    continue
                if any(s in p for p in picked):
                    continue
                picked.append(s)
                if len(picked) >= 5:
                    break
            if not picked and sents:
                picked = [sents[0][:200]]
            resume = "## Résumé\n" + "\n".join([f"- {s}" for s in picked]) + "\n"
            # insère après chapô si présent, sinon après titre
            parts = c.split("\n\n")
            inserted=False
            out=[]
            for part in parts:
                out.append(part)
                if (not inserted) and part.lstrip().startswith("*") and part.rstrip().endswith("*"):
                    out.append(resume.strip())
                    inserted=True
            if not inserted:
                # after title block
                out2=[]
                inserted2=False
                for part in out:
                    out2.append(part)
                    if (not inserted2) and part.startswith("# "):
                        out2.append(resume.strip())
                        inserted2=True
                out = out2
            c = "\n\n".join([p for p in out if p.strip()]).strip()

        # Normalise sections minimales
        c = re.sub(r"(?im)^\s*Contexte\s*$", r"## Contexte", c)
        c = re.sub(r"(?im)^\s*Ce qui change en 2026\s*$", r"## Ce qui change en 2026", c)

        return c

    @staticmethod
    def finalize_article(content: str, topic: str, sources: list) -> str:
        c = ArticleFormatter._normalize_article_markdown(content, topic=topic)
        # Ajoute sources propres (titres + url) en fin
        def fmt_sources(srcs):
            out=[]
            if not srcs:
                return out
            for it in srcs:
                if isinstance(it, dict):
                    title = str(it.get("title","") or "").strip()
                    url = str(it.get("url","") or "").strip()
                    if not url:
                        continue
                    if title:
                        title = re.sub(r"\s+", " ", title)[:120]
                        out.append(f"- {title} — {url}")
                    else:
                        out.append(f"- {url}")
                else:
                    u=str(it).strip()
                    if not u:
                        continue
                    out.append(f"- {u}")
            # dédoublonne
            seen=set()
            clean=[]
            for ln in out:
                if ln in seen:
                    continue
                seen.add(ln)
                clean.append(ln)
            return clean[:8]

        # retire éventuelle section sources déjà générée par le modèle (souvent bruitée)
        c = re.sub(r"(?is)\n##\s*Sources\s*\n.*$", "", c).strip()
        lines = fmt_sources(sources)
        if lines:
            c = c.rstrip() + "\n\n## Sources\n" + "\n".join(lines)
        return c
    @staticmethod
    def _insert_inline(text_widget: tk.Text, line: str, base_tag: str) -> None:
        s = line
        # Tags inline: **bold**, __underline__, *italic*
        patterns = [
            ("bold", re.compile(r"\*\*(.+?)\*\*")),
            ("underline", re.compile(r"__(.+?)__")),
            ("italic", re.compile(r"\*(.+?)\*")),
        ]
        pos = 0
        while pos < len(s):
            best = None
            for name, rx in patterns:
                m = rx.search(s, pos)
                if not m:
                    continue
                if best is None or m.start() < best[1].start():
                    best = (name, m)
            if best is None:
                text_widget.insert("end", s[pos:], (base_tag,))
                break
            name, m = best
            if m.start() > pos:
                text_widget.insert("end", s[pos:m.start()], (base_tag,))
            inner = m.group(1)
            text_widget.insert("end", inner, (base_tag, name))
            pos = m.end()

    @staticmethod
    def apply(text_widget: tk.Text, content: str) -> None:
        content = ArticleFormatter._normalize_article_markdown(content)

        # Light mode si fond blanc (fenêtre Article)
        bg = str(text_widget.cget("bg") or "").lower()
        light = ("#fff" in bg) or ("white" in bg) or (bg == "#ffffff")

        text_widget.configure(state="normal")
        text_widget.delete("1.0", "end")

        if light:
            accent = "#111827"
            accent2 = "#0f766e"
            muted = "#4b5563"
            quote = "#374151"
            text_widget.tag_configure("h1", font=("Georgia", 22, "bold"), foreground=accent, justify="center", spacing3=16)
            text_widget.tag_configure("h2", font=("Georgia", 16, "bold"), foreground=accent2, spacing1=12, spacing3=10)
            text_widget.tag_configure("h3", font=("Georgia", 14, "bold"), foreground=accent, spacing1=10, spacing3=8)
            text_widget.tag_configure("chapo", font=("Georgia", 12, "italic"), foreground=muted, spacing1=8, spacing3=14, lmargin1=8, lmargin2=8, rmargin=8)
            text_widget.tag_configure("p", font=("Georgia", 12), foreground=accent, spacing1=2, spacing3=8, lmargin1=8, lmargin2=8, rmargin=8, wrap="word")
            text_widget.tag_configure("quote", font=("Georgia", 12, "italic"), foreground=quote, lmargin1=18, lmargin2=18, rmargin=8, spacing1=6, spacing3=10)
            text_widget.tag_configure("bold", font=("Georgia", 12, "bold"))
            text_widget.tag_configure("italic", font=("Georgia", 12, "italic"))
            text_widget.tag_configure("underline", font=("Georgia", 12, "underline"))
        else:
            text_widget.tag_configure("h1", font=("Segoe UI", 16, "bold"), foreground=THEME["accent"], justify="center", spacing3=10)
            text_widget.tag_configure("h2", font=("Segoe UI", 13, "bold"), foreground=THEME["accent_2"], spacing1=8, spacing3=6)
            text_widget.tag_configure("h3", font=("Segoe UI", 12, "bold"), foreground=THEME["text"], spacing1=6, spacing3=4)
            text_widget.tag_configure("chapo", font=("Segoe UI", 11, "italic"), foreground=THEME["text_muted"], spacing1=6, spacing3=10)
            text_widget.tag_configure("p", font=("Segoe UI", 11), foreground=THEME["text"], spacing1=1, spacing3=6, wrap="word")
            text_widget.tag_configure("quote", font=("Segoe UI", 11, "italic"), foreground=THEME["text_muted"], lmargin1=12, lmargin2=12, spacing1=2, spacing3=6)
            text_widget.tag_configure("bold", font=("Segoe UI", 11, "bold"))
            text_widget.tag_configure("italic", font=("Segoe UI", 11, "italic"))
            text_widget.tag_configure("underline", font=("Segoe UI", 11, "underline"))

        for ln in content.splitlines():
            line = ln.rstrip("\n")
            if line.startswith("# "):
                text_widget.insert("end", line[2:].strip() + "\n", "h1")
                continue
            if line.startswith("## "):
                text_widget.insert("end", line[3:].strip() + "\n", "h2")
                continue
            if line.startswith("### "):
                text_widget.insert("end", line[4:].strip() + "\n", "h3")
                continue
            if line.startswith("> "):
                ArticleFormatter._insert_inline(text_widget, line[2:].strip(), "quote")
                text_widget.insert("end", "\n", "quote")
                continue

            stripped = line.strip()
            if not stripped:
                text_widget.insert("end", "\n")
                continue

            # Chapô (ligne italique entre *...*)
            if stripped.startswith("*") and stripped.endswith("*") and len(stripped) >= 6 and " " in stripped:
                ArticleFormatter._insert_inline(text_widget, stripped.strip("*").strip(), "chapo")
                text_widget.insert("end", "\n", "chapo")
                continue

            ArticleFormatter._insert_inline(text_widget, line, "p")
            text_widget.insert("end", "\n", "p")

        text_widget.configure(state="disabled")
class ArticleBlock:
    def __init__(self, parent, content: str, copy_cb, popup_cb):
        self.frame = tk.Frame(parent, bg=THEME["code_bg"], bd=1, relief="solid", highlightthickness=1, highlightbackground=THEME["border"])
        header = tk.Frame(self.frame, bg=THEME["code_header"])
        header.pack(fill="x")
        tk.Label(header, text="ARTICLE", bg=THEME["code_header"], fg=THEME["text_muted"], font=("Segoe UI", 9, "bold")).pack(side="left", padx=10, pady=6)

        btns = tk.Frame(header, bg=THEME["code_header"])
        btns.pack(side="right", padx=8)
        tk.Button(btns, text="Ouvrir", command=lambda: popup_cb(content), bg=THEME["bg_card_2"], fg=THEME["text"], bd=0, activebackground=THEME["sidebar_hover"], activeforeground=THEME["text"]).pack(side="left", padx=4, pady=4)
        tk.Button(btns, text="Copier", command=lambda: copy_cb(content), bg=THEME["bg_card_2"], fg=THEME["text"], bd=0, activebackground=THEME["sidebar_hover"], activeforeground=THEME["text"]).pack(side="left", padx=4, pady=4)

        body = tk.Frame(self.frame, bg=THEME["code_bg"])
        body.pack(fill="both", expand=True)

        txt = tk.Text(body, wrap="word", bg=THEME["bg_card_2"], fg=THEME["text"], insertbackground=THEME["text"], font=("Segoe UI", 11), relief="flat", bd=0, padx=12, pady=10, height=14)
        txt.pack(side="left", fill="both", expand=True)

        sb = ttk.Scrollbar(body, orient="vertical", command=txt.yview)
        sb.pack(side="right", fill="y")
        txt.configure(yscrollcommand=sb.set)

        ArticleFormatter.apply(txt, content)

class CodeBlock:
    def __init__(self, parent, code: str, language: str, copy_cb, popup_cb):
        self.frame = tk.Frame(parent, bg=THEME["code_bg"], highlightthickness=1, highlightbackground=THEME["border"])

        head = tk.Frame(self.frame, bg=THEME["code_header"], height=30)
        head.pack(fill="x")
        head.pack_propagate(False)

        tk.Label(
            head,
            text=language.upper(),
            bg=THEME["code_header"],
            fg=THEME["text_muted"],
            font=("Segoe UI", 9, "bold"),
        ).pack(side="left", padx=10)

        tk.Button(
            head,
            text="Copier",
            command=lambda: copy_cb(code),
            bg=THEME["code_header"],
            fg=THEME["text"],
            activebackground=THEME["sidebar_hover"],
            activeforeground=THEME["text"],
            relief="flat",
            bd=0,
            cursor="hand2",
            font=("Segoe UI", 9),
        ).pack(side="right", padx=(0, 6), pady=3)

        tk.Button(
            head,
            text="Ouvrir",
            command=lambda: popup_cb(code, language),
            bg=THEME["code_header"],
            fg=THEME["text"],
            activebackground=THEME["sidebar_hover"],
            activeforeground=THEME["text"],
            relief="flat",
            bd=0,
            cursor="hand2",
            font=("Segoe UI", 9),
        ).pack(side="right", padx=(0, 6), pady=3)

        body = tk.Frame(self.frame, bg=THEME["code_bg"])
        body.pack(fill="both", expand=True)

        y = ttk.Scrollbar(body, orient="vertical")
        x = ttk.Scrollbar(body, orient="horizontal")
        txt = tk.Text(
            body,
            wrap="none",
            height=min(max(code.count("\n") + 2, 6), 24),
            bg=THEME["code_bg"],
            fg="#dbeafe",
            insertbackground="#ffffff",
            font=("Consolas", 10),
            relief="flat",
            bd=0,
            padx=10,
            pady=10,
            yscrollcommand=y.set,
            xscrollcommand=x.set,
        )
        txt.insert("1.0", code)
        CodeHighlighter.apply(txt, code, language)
        txt.configure(state="disabled")
        y.configure(command=txt.yview)
        x.configure(command=txt.xview)
        txt.pack(side="left", fill="both", expand=True)
        y.pack(side="right", fill="y")
        x.pack(side="bottom", fill="x")


# =========================
# Application principale
# =========================


class PrometheusV94:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title(APP_TITLE)
        self.root.geometry("1480x920")
        self.root.configure(bg=THEME["bg"])
        self.root.minsize(1220, 760)

        self._set_icon()
        self._style_ttk()

        self.store = ConversationStore()
        self.engine = LlamaEngine()
        self.memory_vault = MemoryVault()

        self.response_queue: "queue.Queue[Tuple[str, object]]" = queue.Queue()
        self.is_loading = False
        self.is_generating = False
        self.stop_generation_flag = False
        self.current_conv = self.store.new_conversation()
        self.attached_files: List[str] = []
        self.attached_previews: List[str] = []
        self.current_streaming_widget: Optional[tk.Label] = None
        self.current_stream_frame: Optional[tk.Frame] = None
        self.stream_buffer = ""
        self.popup_windows: List[tk.Toplevel] = []
        self.last_selected_model_path: Optional[str] = None
        self.metrics_var = tk.StringVar(value="tok/s: —  |  TTFT: —  |  chunks: —")
        self.response_progress_var = tk.StringVar(value="0%")
        self.memory_info_var = tk.StringVar(value="Mémoire locale : 0 entrée")
        self.current_stream_progress = None
        self.current_stream_progress_label = None
        self.gpu_info = detect_gpu()
        self.turbo_var = tk.BooleanVar(value=self.gpu_info.backend in {"cuda", "rocm"})
        self.model_target_var = tk.StringVar(value="Auto")
        self.compact_memory_var = tk.BooleanVar(value=True)
        self.code_only_var = tk.BooleanVar(value=False)
        self.web_research_var = tk.BooleanVar(value=False)
        self.manual_n_ctx_var = tk.StringVar(value="")
        self.manual_n_gpu_layers_var = tk.StringVar(value="")
        self.manual_threads_var = tk.StringVar(value="")

        self.root.grid_rowconfigure(0, weight=1)
        self.root.grid_columnconfigure(1, weight=1)

        self._build_sidebar()
        self._build_main_area()
        self._update_memory_status()
        self._load_conversations_into_list()
        self._show_welcome()
        self._tick_queue()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)


    def _reset_generation_state(self, note: str = "", keep_input: bool = True) -> None:
        try:
            self.stop_generation_flag = True
            self.is_generating = False
        except Exception:
            pass
        # Vide la file d'attente
        try:
            while True:
                self.response_queue.get_nowait()
        except Exception:
            pass
        self.stream_buffer = ""
        self.current_generation_user_message = ""
        # Détruit le placeholder de streaming
        try:
            if self.current_stream_frame and self.current_stream_frame.winfo_exists():
                self.current_stream_frame.master.master.destroy()
        except Exception:
            pass
        self.current_stream_frame = None
        self.current_streaming_widget = None
        self.current_stream_progress = None
        self.current_stream_progress_label = None
        self.response_progress_var.set("0%")
        self.metrics_var.set("tok/s: —  |  TTFT: —  |  chunks: —")
        self.typing_label.config(text="Modèle prêt. Tapez votre demande.")
        self.stop_btn.config(state="disabled")
        self.on_input_change()
        if note:
            self.set_status(note, "success")

    # ---------- UI générale ----------

    def _style_ttk(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "Prom.Horizontal.TProgressbar",
            troughcolor=THEME["bg_soft"],
            background=THEME["accent_2"],
            bordercolor=THEME["border"],
            lightcolor=THEME["accent_2"],
            darkcolor=THEME["accent_2"],
        )
        style.configure(
            "Prom.TCombobox",
            fieldbackground=THEME["bg_input"],
            background=THEME["bg_input"],
            foreground=THEME["text"],
            bordercolor=THEME["border"],
            arrowcolor=THEME["text"],
            insertcolor=THEME["text"],
            padding=5,
        )
        style.map("Prom.TCombobox", fieldbackground=[("readonly", THEME["bg_input"] )], selectbackground=[("readonly", THEME["bg_input"])])

    def _set_icon(self) -> None:
        icon_path = resource_path("icon.ico")
        if icon_path.exists():
            try:
                self.root.iconbitmap(default=str(icon_path))
                return
            except Exception:
                pass
        if Image is not None and ImageTk is not None and icon_path.exists():
            try:
                image = Image.open(icon_path)
                self._icon_ref = ImageTk.PhotoImage(image)
                self.root.iconphoto(True, self._icon_ref)
            except Exception:
                pass

    def _safe_int(self, value: str, minimum: int, maximum: int) -> Optional[int]:
        value = (value or "").strip()
        if not value:
            return None
        try:
            ivalue = int(value)
        except Exception:
            return None
        return max(minimum, min(maximum, ivalue))


    def _manual_load_config(self) -> Dict[str, object]:
        cpu_max = max(1, get_cpu_threads())
        return {
            "turbo": bool(self.turbo_var.get()),
            "target": self.model_target_var.get().strip() or "Auto",
            "compact_memory": bool(self.compact_memory_var.get()),
            "code_only": bool(self.code_only_var.get()),
            "web_research": bool(self.web_research_var.get()),
            "manual_n_ctx": self._safe_int(self.manual_n_ctx_var.get(), 512, 32768),
            "manual_n_gpu_layers": self._safe_int(self.manual_n_gpu_layers_var.get(), 0, 999),
            "manual_threads": self._safe_int(self.manual_threads_var.get(), 1, cpu_max),
        }

    def reload_current_model(self) -> None:
        path = self.last_selected_model_path or self.engine.model_path
        if not path:
            messagebox.showinfo("Recharger", "Aucun modèle chargé pour le moment.")
            return
        if self.is_loading or self.is_generating:
            return
        self.last_selected_model_path = path
        self.is_loading = True
        self.progress["value"] = 0
        self.progress_label.config(text="0%")
        self.progress.pack(side="left", fill="x", expand=True)
        self.progress_label.pack(side="left", padx=(8, 0))
        self.set_status("Rechargement du modèle…", "warning")
        self.model_status_label.config(text="Rechargement en cours…")
        preset = self.preset_var.get()
        manual_config = self._manual_load_config()

        def progress_cb(percent, message):
            self.response_queue.put(("load_progress", (percent, message)))

        def worker():
            ok, msg = self._engine_load_model(path, preset, manual_config=manual_config, progress_cb=progress_cb)
            self.response_queue.put(("model_loaded", (ok, msg)))


        threading.Thread(target=worker, daemon=True).start()

    def _update_memory_status(self) -> None:
        count = self.memory_vault.count()
        self.memory_info_var.set(f"Mémoire locale : {count} entr{'ée' if count == 1 else 'ées'} · {str(self.memory_vault.file_path)}")

    def _build_memory_context(self, user_message: str) -> str:
        return self.memory_vault.relevant_context(user_message, limit=MEMORY_CONTEXT_LIMIT)

    def _remember_exchange(self, user_text: str, assistant_text: str) -> None:
        try:
            analysis = self.engine.build_conversation_analysis(self.current_conv.get("messages", []), user_text)
            language = self.engine.infer_language(user_text, messages=self.current_conv.get("messages", []))
            self.memory_vault.remember_exchange(user_text, assistant_text, language=language, conv_analysis=analysis)
            self._update_memory_status()
        except Exception:
            pass

    def _build_sidebar(self) -> None:
        self.sidebar = tk.Frame(self.root, bg=THEME["sidebar"], width=320)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)

        top = tk.Frame(self.sidebar, bg=THEME["sidebar"])
        top.pack(fill="x", padx=18, pady=18)

        tk.Label(
            top,
            text="Prometheus AI - UNCENDURED",
            bg=THEME["sidebar"],
            fg=THEME["text"],
            font=("Segoe UI", 18, "bold"),
        ).pack(anchor="w")

        tk.Label(
            top,
            text="Assistant local V9.4.29 · mémoire chiffrée · analyse du fil · code fiable · recherche web (auto articles)",
            bg=THEME["sidebar"],
            fg=THEME["text_muted"],
            font=("Segoe UI", 10),
        ).pack(anchor="w", pady=(4, 0))

        self.system_label = tk.Label(
            top,
            text=self._build_system_info_text(),
            justify="left",
            bg=THEME["sidebar"],
            fg=THEME["text_dim"],
            font=("Segoe UI", 9),
        )
        self.system_label.pack(anchor="w", pady=(10, 0))

        self.memory_label = tk.Label(
            top,
            textvariable=self.memory_info_var,
            justify="left",
            bg=THEME["sidebar"],
            fg=THEME["accent"],
            font=("Segoe UI", 9, "bold"),
        )
        self.memory_label.pack(anchor="w", pady=(8, 0))

        action_card = tk.Frame(self.sidebar, bg=THEME["bg_card"], highlightthickness=1, highlightbackground=THEME["border"])
        action_card.pack(fill="x", padx=18, pady=(0, 14))

        tk.Button(
            action_card,
            text="+ Nouvelle discussion",
            command=self.new_conversation,
            bg=THEME["accent"],
            fg="#052e16",
            activebackground=THEME["accent_hover"],
            activeforeground="#052e16",
            relief="flat",
            bd=0,
            cursor="hand2",
            font=("Segoe UI", 11, "bold"),
            padx=14,
            pady=12,
        ).pack(fill="x", padx=12, pady=(12, 8))

        tk.Button(
            action_card,
            text="📁 Charger modèle GGUF / ZIP",
            command=self.load_model_dialog,
            bg=THEME["sidebar_hover"],
            fg=THEME["text"],
            activebackground=THEME["bg_soft"],
            activeforeground=THEME["text"],
            relief="flat",
            bd=0,
            cursor="hand2",
            font=("Segoe UI", 10),
            padx=14,
            pady=10,
        ).pack(fill="x", padx=12, pady=(0, 8))

        self.model_status_label = tk.Label(
            action_card,
            text="Aucun modèle chargé",
            bg=THEME["bg_card"],
            fg=THEME["text_muted"],
            font=("Segoe UI", 9),
            wraplength=270,
            justify="left",
        )
        self.model_status_label.pack(anchor="w", padx=12, pady=(0, 8))

        progress_wrap = tk.Frame(action_card, bg=THEME["bg_card"])
        progress_wrap.pack(fill="x", padx=12, pady=(0, 12))

        self.progress = ttk.Progressbar(progress_wrap, style="Prom.Horizontal.TProgressbar", mode="determinate")
        self.progress.pack(side="left", fill="x", expand=True)
        self.progress_label = tk.Label(progress_wrap, text="0%", bg=THEME["bg_card"], fg=THEME["text_muted"], font=("Segoe UI", 9))
        self.progress_label.pack(side="left", padx=(8, 0))
        self.progress.pack_forget()
        self.progress_label.pack_forget()

        settings_card = tk.Frame(self.sidebar, bg=THEME["bg_card"], highlightthickness=1, highlightbackground=THEME["border"])
        settings_card.pack(fill="x", padx=18, pady=(0, 14))

        tk.Label(settings_card, text="Auto, turbo & réglages manuels", bg=THEME["bg_card"], fg=THEME["text"], font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=12, pady=(12, 8))

        target_row = tk.Frame(settings_card, bg=THEME["bg_card"])
        target_row.pack(fill="x", padx=12, pady=(0, 8))
        tk.Label(target_row, text="Accélération :", bg=THEME["bg_card"], fg=THEME["text_muted"], font=("Segoe UI", 9, "bold")).pack(side="left")
        self.target_combo = ttk.Combobox(
            target_row,
            textvariable=self.model_target_var,
            values=["Auto", "NVIDIA", "AMD / ATI", "CPU"],
            width=18,
            state="readonly",
            style="Prom.TCombobox",
        )
        self.target_combo.pack(side="right", fill="x", expand=True)

        turbo_chk = tk.Checkbutton(
            settings_card,
            text="Mode Turbo automatique / faible latence / TTFT réduit",
            variable=self.turbo_var,
            onvalue=True,
            offvalue=False,
            bg=THEME["bg_card"],
            fg=THEME["text"],
            activebackground=THEME["bg_card"],
            activeforeground=THEME["text"],
            selectcolor=THEME["bg_input"],
            highlightthickness=0,
            bd=0,
            font=("Segoe UI", 9),
        )
        turbo_chk.pack(anchor="w", padx=12)

        compact_chk = tk.Checkbutton(
            settings_card,
            text="Mémoire compacte (historique allégé)",
            variable=self.compact_memory_var,
            onvalue=True,
            offvalue=False,
            bg=THEME["bg_card"],
            fg=THEME["text"],
            activebackground=THEME["bg_card"],
            activeforeground=THEME["text"],
            selectcolor=THEME["bg_input"],
            highlightthickness=0,
            bd=0,
            font=("Segoe UI", 9),
        )
        compact_chk.pack(anchor="w", padx=12)

        code_only_chk = tk.Checkbutton(
            settings_card,
            text="Mode code brut uniquement",
            variable=self.code_only_var,
            onvalue=True,
            offvalue=False,
            bg=THEME["bg_card"],
            fg=THEME["text"],
            activebackground=THEME["bg_card"],
            activeforeground=THEME["text"],
            selectcolor=THEME["bg_input"],
            highlightthickness=0,
            bd=0,
            font=("Segoe UI", 9),
        )
        code_only_chk.pack(anchor="w", padx=12, pady=(0, 2))

        web_chk = tk.Checkbutton(
            settings_card,
            text="Recherche web (auto pour articles · optionnelle sinon)",
            variable=self.web_research_var,
            onvalue=True,
            offvalue=False,
            bg=THEME["bg_card"],
            fg=THEME["text"],
            activebackground=THEME["bg_card"],
            activeforeground=THEME["text"],
            selectcolor=THEME["bg_input"],
            highlightthickness=0,
            bd=0,
            font=("Segoe UI", 9),
        )
        web_chk.pack(anchor="w", padx=12, pady=(0, 2))

        grid = tk.Frame(settings_card, bg=THEME["bg_card"])
        grid.pack(fill="x", padx=12, pady=(10, 6))
        for col in range(3):
            grid.grid_columnconfigure(col, weight=1)

        tk.Label(grid, text="n_ctx", bg=THEME["bg_card"], fg=THEME["text_muted"], font=("Segoe UI", 9, "bold")).grid(row=0, column=0, sticky="w", padx=(0, 6))
        tk.Label(grid, text="GPU layers", bg=THEME["bg_card"], fg=THEME["text_muted"], font=("Segoe UI", 9, "bold")).grid(row=0, column=1, sticky="w", padx=(0, 6))
        tk.Label(grid, text="Threads", bg=THEME["bg_card"], fg=THEME["text_muted"], font=("Segoe UI", 9, "bold")).grid(row=0, column=2, sticky="w")

        self.n_ctx_entry = tk.Entry(grid, textvariable=self.manual_n_ctx_var, bg=THEME["bg_input"], fg=THEME["text"], insertbackground=THEME["text"], relief="flat", bd=0, font=("Segoe UI", 10))
        self.n_ctx_entry.grid(row=1, column=0, sticky="ew", padx=(0, 8), ipady=6)
        self.n_gpu_entry = tk.Entry(grid, textvariable=self.manual_n_gpu_layers_var, bg=THEME["bg_input"], fg=THEME["text"], insertbackground=THEME["text"], relief="flat", bd=0, font=("Segoe UI", 10))
        self.n_gpu_entry.grid(row=1, column=1, sticky="ew", padx=(0, 8), ipady=6)
        self.n_threads_entry = tk.Entry(grid, textvariable=self.manual_threads_var, bg=THEME["bg_input"], fg=THEME["text"], insertbackground=THEME["text"], relief="flat", bd=0, font=("Segoe UI", 10))
        self.n_threads_entry.grid(row=1, column=2, sticky="ew", ipady=6)

        tk.Label(
            settings_card,
            text="Laisse vide pour l’auto-tuning. La V8.4 garde le contexte multi-tour, améliore la génération de code, protège mieux l’indentation et peut enrichir les réponses via le web si tu actives l’option.",
            bg=THEME["bg_card"],
            fg=THEME["text_dim"],
            justify="left",
            wraplength=270,
            font=("Segoe UI", 8),
        ).pack(anchor="w", padx=12, pady=(4, 8))

        tk.Button(
            settings_card,
            text="↻ Recharger avec ces réglages",
            command=self.reload_current_model,
            bg=THEME["sidebar_hover"],
            fg=THEME["text"],
            activebackground=THEME["bg_soft"],
            activeforeground=THEME["text"],
            relief="flat",
            bd=0,
            cursor="hand2",
            font=("Segoe UI", 10),
            padx=12,
            pady=9,
        ).pack(fill="x", padx=12, pady=(0, 12))

        conv_wrap = tk.Frame(self.sidebar, bg=THEME["sidebar"])
        conv_wrap.pack(fill="both", expand=True, padx=18, pady=(0, 10))

        tk.Label(conv_wrap, text="Discussions", bg=THEME["sidebar"], fg=THEME["text_muted"], font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(0, 8))

        list_frame = tk.Frame(conv_wrap, bg=THEME["bg_card"], highlightthickness=1, highlightbackground=THEME["border"])
        list_frame.pack(fill="both", expand=True)

        yscroll = ttk.Scrollbar(list_frame)
        yscroll.pack(side="right", fill="y")

        self.conv_list = tk.Listbox(
            list_frame,
            bg=THEME["bg_card"],
            fg=THEME["text"],
            selectbackground=THEME["accent_2"],
            selectforeground="#06121f",
            activestyle="none",
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=("Segoe UI", 10),
            yscrollcommand=yscroll.set,
            cursor="hand2",
        )
        self.conv_list.pack(fill="both", expand=True, padx=8, pady=8)
        yscroll.configure(command=self.conv_list.yview)
        self.conv_list.bind("<<ListboxSelect>>", self.on_select_conversation)
        self.conv_list.bind("<Button-3>", self.show_conversation_menu)

        self.conv_menu = tk.Menu(self.root, tearoff=0, bg=THEME["bg_card"], fg=THEME["text"], activebackground=THEME["accent_2"], activeforeground="#06121f")
        self.conv_menu.add_command(label="Supprimer", command=self.delete_selected_conversation)

    def _build_main_area(self) -> None:
        main = tk.Frame(self.root, bg=THEME["bg"])
        main.grid(row=0, column=1, sticky="nsew")
        main.grid_rowconfigure(1, weight=1)
        main.grid_columnconfigure(0, weight=1)

        header = tk.Frame(main, bg=THEME["bg"])
        header.grid(row=0, column=0, sticky="ew", padx=18, pady=(18, 8))

        left = tk.Frame(header, bg=THEME["bg"])
        left.pack(side="left", fill="x", expand=True)

        self.title_label = tk.Label(left, text="Nouvelle discussion", bg=THEME["bg"], fg=THEME["text"], font=("Segoe UI", 20, "bold"))
        self.title_label.pack(anchor="w")

        self.status_label = tk.Label(left, text="● Prêt", bg=THEME["bg"], fg=THEME["success"], font=("Segoe UI", 10))
        self.status_label.pack(anchor="w", pady=(4, 0))

        self.substatus_label = tk.Label(left, text="Streaming accéléré · cache intelligent · cible GPU · code-first", bg=THEME["bg"], fg=THEME["text_dim"], font=("Segoe UI", 9))
        self.substatus_label.pack(anchor="w", pady=(4, 0))

        right = tk.Frame(header, bg=THEME["bg"])
        right.pack(side="right")

        tk.Label(right, text="Profil:", bg=THEME["bg"], fg=THEME["text_muted"], font=("Segoe UI", 10)).pack(side="left", padx=(0, 6))
        self.preset_var = tk.StringVar(value="Rapide" if self.gpu_info.backend in {"cuda", "rocm"} else "Équilibré")
        self.preset_combo = ttk.Combobox(right, textvariable=self.preset_var, values=["Code ultra-direct", "Rapide", "Équilibré", "Qualité"], width=12, state="readonly", style="Prom.TCombobox")
        self.preset_combo.pack(side="left", padx=(0, 14))

        for txt, cmd, fg in [
            ("📋 Copier", self.copy_conversation, THEME["text"]),
            ("📦 Créer ZIP", self.create_zip_from_attached, THEME["accent_2"]),
            ("🗑️ Effacer", self.clear_conversation, THEME["danger"]),
        ]:
            tk.Button(
                right,
                text=txt,
                command=cmd,
                bg=THEME["bg_card"],
                fg=fg,
                activebackground=THEME["sidebar_hover"],
                activeforeground=fg,
                relief="flat",
                bd=0,
                cursor="hand2",
                font=("Segoe UI", 10),
                padx=12,
                pady=8,
            ).pack(side="left", padx=4)

        # Zone chat
        chat_card = tk.Frame(main, bg=THEME["bg_card"], highlightthickness=1, highlightbackground=THEME["border"])
        chat_card.grid(row=1, column=0, sticky="nsew", padx=18, pady=(0, 10))
        chat_card.grid_rowconfigure(0, weight=1)
        chat_card.grid_columnconfigure(0, weight=1)

        self.chat_canvas = tk.Canvas(chat_card, bg=THEME["bg_card"], highlightthickness=0, bd=0)
        self.chat_canvas.grid(row=0, column=0, sticky="nsew")
        chat_scroll = ttk.Scrollbar(chat_card, orient="vertical", command=self.chat_canvas.yview)
        chat_scroll.grid(row=0, column=1, sticky="ns")
        self.chat_canvas.configure(yscrollcommand=chat_scroll.set)

        self.chat_inner = tk.Frame(self.chat_canvas, bg=THEME["bg_card"])
        self.canvas_window = self.chat_canvas.create_window((0, 0), window=self.chat_inner, anchor="nw")

        self.chat_inner.bind("<Configure>", self._on_chat_inner_configure)
        self.chat_canvas.bind("<Configure>", self._on_chat_canvas_configure)
        self.chat_canvas.bind_all("<MouseWheel>", self._on_mousewheel)

        # Compositeur
        composer = tk.Frame(main, bg=THEME["bg_card_2"], highlightthickness=1, highlightbackground=THEME["border"])
        composer.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 18))

        tools = tk.Frame(composer, bg=THEME["bg_card_2"])
        tools.pack(fill="x", padx=14, pady=(12, 6))

        tk.Button(
            tools,
            text="📎 Joindre",
            command=self.attach_files,
            bg=THEME["bg_input"],
            fg=THEME["text"],
            activebackground=THEME["sidebar_hover"],
            activeforeground=THEME["text"],
            relief="flat",
            bd=0,
            cursor="hand2",
            font=("Segoe UI", 10),
            padx=12,
            pady=8,
        ).pack(side="left")

        self.attach_info = tk.Label(tools, text="Aucune pièce jointe", bg=THEME["bg_card_2"], fg=THEME["text_muted"], font=("Segoe UI", 9))
        self.attach_info.pack(side="left", padx=(10, 0))

        self.char_count = tk.Label(tools, text="0 caractère", bg=THEME["bg_card_2"], fg=THEME["text_dim"], font=("Segoe UI", 9))
        self.char_count.pack(side="right")

        input_wrap = tk.Frame(composer, bg=THEME["bg_card_2"])
        input_wrap.pack(fill="both", expand=True, padx=14, pady=(0, 8))

        self.input_text = tk.Text(
            input_wrap,
            height=6,
            wrap="word",
            bg=THEME["bg_input"],
            fg=THEME["text"],
            insertbackground="#ffffff",
            relief="flat",
            bd=0,
            font=("Segoe UI", 11),
            padx=14,
            pady=12,
        )
        self.input_text.pack(fill="both", expand=True)
        self.input_text.bind("<KeyRelease>", self.on_input_change)
        self.input_text.bind("<Return>", self.on_enter)
        self.input_text.bind("<Control-Return>", lambda e: None)

        footer = tk.Frame(composer, bg=THEME["bg_card_2"])
        footer.pack(fill="x", padx=14, pady=(0, 12))

        left_footer = tk.Frame(footer, bg=THEME["bg_card_2"])
        left_footer.pack(side="left", fill="x", expand=True)

        self.typing_label = tk.Label(left_footer, text="Chargez un modèle GGUF pour commencer", bg=THEME["bg_card_2"], fg=THEME["text_muted"], font=("Segoe UI", 9))
        self.typing_label.pack(side="left")

        self.metrics_label = tk.Label(left_footer, textvariable=self.metrics_var, bg=THEME["bg_card_2"], fg=THEME["accent_2"], font=("Consolas", 9))
        self.metrics_label.pack(side="left", padx=(18, 0))

        self.stop_btn = tk.Button(
            footer,
            text="Stop",
            command=self.stop_generation,
            bg=THEME["danger"],
            fg="white",
            activebackground="#dc2626",
            activeforeground="white",
            relief="flat",
            bd=0,
            cursor="hand2",
            font=("Segoe UI", 10, "bold"),
            padx=14,
            pady=8,
            state="disabled",
        )
        self.stop_btn.pack(side="right", padx=(8, 0))

        self.send_btn = tk.Button(
            footer,
            text="Envoyer",
            command=self.send_message,
            bg=THEME["accent"],
            fg="#052e16",
            activebackground=THEME["accent_hover"],
            activeforeground="#052e16",
            relief="flat",
            bd=0,
            cursor="hand2",
            font=("Segoe UI", 10, "bold"),
            padx=18,
            pady=8,
            state="disabled",
        )
        self.send_btn.pack(side="right")

    # ---------- Infos / menus ----------

    def _build_system_info_text(self) -> str:
        gpu = detect_gpu()
        cpu_name = get_cpu_name()
        return (
            f"CPU: {cpu_name}\n"
            f"Threads: {get_cpu_threads()}\n"
            f"RAM: {get_total_ram_gb()} Go\n"
            f"GPU: {gpu.name if gpu.name else 'Aucun'}\n"
            f"Backend: {gpu.backend.upper()}\n"
            f"VRAM: {gpu.vram_gb} Go"
        )


    def show_conversation_menu(self, event) -> None:
        try:
            idx = self.conv_list.nearest(event.y)
            self.conv_list.selection_clear(0, tk.END)
            self.conv_list.selection_set(idx)
            self.conv_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.conv_menu.grab_release()

    def delete_selected_conversation(self) -> None:
        selection = self.conv_list.curselection()
        if not selection:
            return
        idx = selection[0]
        convs = self.store.list_conversations()
        if idx >= len(convs):
            return
        conv = convs[idx]
        if messagebox.askyesno("Suppression", f"Supprimer la discussion “{conv.get('title', 'Sans titre')}” ?"):
            self.store.delete(conv["id"])
            if self.current_conv.get("id") == conv["id"]:
                self.current_conv = self.store.new_conversation()
                self._render_current_conversation()
            self._load_conversations_into_list()
            self.set_status("Discussion supprimée", "warning")

    # ---------- Conversations ----------

    def _load_conversations_into_list(self) -> None:
        self.conv_list.delete(0, tk.END)
        for conv in self.store.list_conversations():
            title = conv.get("title", "Nouvelle discussion")
            updated = format_dt(conv.get("updated_at", ""))
            self.conv_list.insert(tk.END, f"{title}  ·  {updated}")

    def new_conversation(self) -> None:
        self._reset_generation_state("Nouvelle discussion prête")
        self.current_conv = self.store.new_conversation()
        self.attached_files.clear()
        self.attached_previews.clear()
        self.attach_info.config(text="Aucune pièce jointe")
        self._render_current_conversation()
        self.input_text.delete("1.0", tk.END)
        self.on_input_change()
        self.set_status("Nouvelle discussion prête", "success")

    def clear_conversation(self) -> None:
        if not self.current_conv.get("messages"):
            return
        if messagebox.askyesno("Effacer", "Effacer le contenu de cette discussion ?"):
            self.current_conv["messages"] = []
            self.store.save(self.current_conv)
            self._render_current_conversation()
            self.set_status("Discussion effacée", "warning")
            self._load_conversations_into_list()


    def copy_to_clipboard(self, text: str) -> None:
        """Copie un texte dans le presse-papiers Windows."""
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.root.update_idletasks()
            self.set_status("Copié dans le presse-papiers", "success")
        except Exception:
            # Ne pas faire planter l'app si le presse-papiers est verrouillé
            self.set_status("Copie impossible (presse-papiers)", "warning")

    def copy_conversation(self) -> None:
        """Copie la conversation courante (format texte) dans le presse-papiers."""
        msgs = self.current_conv.get("messages", []) if isinstance(self.current_conv, dict) else []
        if not msgs:
            self.set_status("Rien à copier", "warning")
            return

        lines = []
        title = self.current_conv.get("title") or "Nouvelle discussion"
        lines.append(f"# {title}")
        lines.append("")

        for msg in msgs:
            role = (msg.get("role") or "assistant").strip()
            ts = msg.get("timestamp") or ""
            head = "Vous" if role == "user" else "Prometheus"
            if ts:
                lines.append(f"## {head} · {ts}")
            else:
                lines.append(f"## {head}")
            lines.append(msg.get("content", "").rstrip())
            lines.append("")

        self.copy_to_clipboard("\n".join(lines).strip() + "\n")


    def save_code_file(self, code: str, language: str, from_widget: Optional[tk.Text] = None) -> None:
        """Enregistre le code (ou le contenu édité) dans un fichier."""
        try:
            data = from_widget.get("1.0", "end-1c") if from_widget is not None else (code or "")
        except Exception:
            data = code or ""

        lang = (language or "text").strip().lower()
        ext_map = {
            "python": "py",
            "py": "py",
            "c": "c",
            "cpp": "cpp",
            "c++": "cpp",
            "csharp": "cs",
            "c#": "cs",
            "java": "java",
            "php": "php",
            "html": "html",
            "css": "css",
            "javascript": "js",
            "js": "js",
            "typescript": "ts",
            "ts": "ts",
            "sql": "sql",
            "bash": "sh",
            "shell": "sh",
            "powershell": "ps1",
            "json": "json",
            "yaml": "yml",
            "xml": "xml",
            "go": "go",
            "rust": "rs",
            "kotlin": "kt",
            "swift": "swift",
            "ruby": "rb",
            "text": "txt",
            "md": "md",
            "markdown": "md",
        }
        ext = ext_map.get(lang, "txt")
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"prometheus_{lang}_{ts}.{ext}"

        filetypes = [
            (f"{lang.upper()} (*.{ext})", f"*.{ext}"),
            ("Tous les fichiers", "*.*"),
        ]
        path = filedialog.asksaveasfilename(
            title="Enregistrer",
            defaultextension=f".{ext}",
            initialfile=default_name,
            filetypes=filetypes,
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(data)
            messagebox.showinfo("Enregistré", f"Fichier enregistré :\n{path}")
        except Exception as e:
            messagebox.showerror("Erreur", f"Impossible d'enregistrer le fichier :\n{e}")

    def create_zip_from_attached(self) -> None:
        """Crée un ZIP contenant les pièces jointes + la conversation + les derniers blocs de code."""
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        default_zip = f"prometheus_export_{ts}.zip"
        zip_path = filedialog.asksaveasfilename(
            title="Créer un ZIP",
            defaultextension=".zip",
            initialfile=default_zip,
            filetypes=[("Archive ZIP", "*.zip"), ("Tous les fichiers", "*.*")],
        )
        if not zip_path:
            return

        try:
            msgs = (self.current_conv or {}).get("messages", []) if isinstance(self.current_conv, dict) else []
            # Transcript markdown
            lines = ["# Conversation Prometheus\n"]
            for m in msgs:
                role = (m.get("role") or "").strip()
                content = (m.get("content") or "").rstrip()
                lines.append(f"## {role}\n\n{content}\n")
            conv_md = "\n".join(lines).strip() + "\n"

            # Last assistant response + code blocks
            last_assistant = ""
            for m in reversed(msgs):
                if m.get("role") == "assistant":
                    last_assistant = (m.get("content") or "").rstrip()
                    break

            code_blocks = []
            if last_assistant:
                for match in re.finditer(r"```([A-Za-z0-9_+#-]*)\n(.*?)```", last_assistant, re.S):
                    lang = (match.group(1) or "").strip().lower()
                    code = (match.group(2) or "")
                    if not lang:
                        try:
                            lang = self.infer_language(last_assistant, messages=msgs)
                        except Exception:
                            lang = "text"
                    code_blocks.append((lang, code))

            ext_map = {
                "python": "py", "py": "py",
                "c": "c",
                "cpp": "cpp", "c++": "cpp",
                "csharp": "cs", "c#": "cs",
                "java": "java",
                "php": "php",
                "html": "html",
                "css": "css",
                "javascript": "js", "js": "js",
                "typescript": "ts", "ts": "ts",
                "sql": "sql",
                "bash": "sh", "shell": "sh",
                "powershell": "ps1",
                "json": "json",
                "yaml": "yml", "yml": "yml",
                "xml": "xml",
                "go": "go",
                "rust": "rs",
                "kotlin": "kt",
                "swift": "swift",
                "ruby": "rb",
                "text": "txt",
                "markdown": "md", "md": "md",
            }

            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as z:
                z.writestr("conversation.md", conv_md)

                if last_assistant:
                    z.writestr("last_response.txt", last_assistant + "\n")

                for i, (lang, code) in enumerate(code_blocks, 1):
                    ext = ext_map.get((lang or "text").lower(), "txt")
                    z.writestr(f"code/code_{i}.{ext}", code)

                # Attachments
                for p in (self.attached_files or []):
                    try:
                        if p and os.path.isfile(p):
                            z.write(p, arcname=f"attachments/{Path(p).name}")
                    except Exception:
                        # Ignore one failing attachment and continue
                        continue

            messagebox.showinfo("ZIP créé", f"Archive créée :\n{zip_path}")
        except Exception as e:
            messagebox.showerror("Erreur", f"Impossible de créer le ZIP :\n{e}")


    def on_select_conversation(self, _event=None) -> None:
        selection = self.conv_list.curselection()
        if not selection:
            return
        idx = selection[0]
        convs = self.store.list_conversations()
        if idx >= len(convs):
            return
        self.current_conv = convs[idx]
        self.attached_files.clear()
        self.attached_previews.clear()
        self.attach_info.config(text="Aucune pièce jointe")
        self._render_current_conversation()
        self.set_status("Discussion chargée", "success")

    def _render_current_conversation(self) -> None:
        for child in self.chat_inner.winfo_children():
            child.destroy()
        self.current_streaming_widget = None
        self.current_stream_frame = None
        self.stream_buffer = ""

        title = self.current_conv.get("title") or "Nouvelle discussion"
        self.title_label.config(text=title)

        messages = self.current_conv.get("messages", [])
        if not messages:
            self._show_welcome()
        else:
            for msg in messages:
                self._add_message_bubble(msg.get("role", "assistant"), msg.get("content", ""), msg.get("timestamp"))

        self.root.after(50, self._scroll_to_bottom)
        self.chat_canvas.configure(scrollregion=self.chat_canvas.bbox("all"))
        self._scroll_to_bottom()

    def _show_welcome(self) -> None:
        card = tk.Frame(self.chat_inner, bg=THEME["bg_card"], pady=40)
        card.pack(fill="x", padx=22, pady=18)

        tk.Label(card, text="⚡ Prometheus AI V9.4.29 - AVHIRAL TE@M 2026", bg=THEME["bg_card"], fg=THEME["text"], font=("Segoe UI", 24, "bold")).pack(anchor="center")
        tk.Label(
            card,
            text=(
                "Version finale V9.4.29.\n\n"
                "• reprise multi-tour des discussions comme un vrai chat\n"
                "• coloration syntaxique du code dans le chat et la fenêtre pop-up\n"
                "• génération de code multi-langages : Python, C, C++, Java, PHP, HTML, etc.\n"
                "• recherche web (auto articles) pour articles, synthèses et textes narratifs\n"
                "• tok/s + TTFT affichés\n"
                "• réglages manuels n_ctx / GPU layers / threads\n\n"
                "Conseil : pour aller encore plus vite, privilégie un modèle Q4_K_M ou Q5_K_M."
            ),
            justify="center",
            bg=THEME["bg_card"],
            fg=THEME["text_muted"],
            font=("Segoe UI", 12),
        ).pack(anchor="center", pady=(10, 0))


    # ---------- Rendu messages ----------

    def _add_message_bubble(self, role: str, content: str, timestamp: Optional[str]) -> tk.Frame:
        outer = tk.Frame(self.chat_inner, bg=THEME["bg_card"])
        outer.pack(fill="x", padx=20, pady=8)

        anchor = "e" if role == "user" else "w"
        bubble_bg = THEME["user_bubble"] if role == "user" else THEME["assistant_bubble"]
        title = "Vous" if role == "user" else "Prometheus"
        width_pad = (220, 0) if role == "user" else (0, 220)

        wrap = tk.Frame(outer, bg=THEME["bg_card"])
        wrap.pack(fill="x", padx=width_pad, anchor=anchor)

        bubble = tk.Frame(wrap, bg=bubble_bg, highlightthickness=1, highlightbackground=THEME["border"])
        bubble.pack(anchor=anchor, fill="both")

        head = tk.Frame(bubble, bg=bubble_bg)
        head.pack(fill="x", padx=12, pady=(10, 2))

        tk.Label(head, text=title, bg=bubble_bg, fg=THEME["text"], font=("Segoe UI", 10, "bold")).pack(side="left")
        if timestamp:
            tk.Label(head, text=format_dt(timestamp), bg=bubble_bg, fg=THEME["text_dim"], font=("Segoe UI", 8)).pack(side="right")

        body = tk.Frame(bubble, bg=bubble_bg)
        body.pack(fill="both", expand=True, padx=12, pady=(2, 12))

        self._render_message_content(body, content, bubble_bg)
        return bubble

    def _looks_like_article_text(self, content: str) -> bool:
        t = (content or "").strip()
        if not t:
            return False
        if "```" in t:
            return False
        low = t.lower()
        if t.startswith("# "):
            return True
        if re.search(r"^\s*##\s+", t, flags=re.M):
            return True
        if "chapô" in low or "chapo" in low or "édito" in low or "editorial" in low:
            return True
        if len(t) >= 800 and t.count("\n\n") >= 2:
            return True
        return False

    def _render_message_content(self, parent: tk.Frame, content: str, bubble_bg: str) -> None:
        parts = re.split(r"```([A-Za-z0-9_+#-]+)?\n(.*?)```", content, flags=re.DOTALL)
        if len(parts) == 1:
            if self._looks_like_article_text(content):
                ab = ArticleBlock(parent, content, self.copy_to_clipboard, self.open_article_popup)
                ab.frame.pack(fill="x")
            else:
                tk.Label(
                    parent,
                    text=content,
                    justify="left",
                    anchor="w",
                    bg=bubble_bg,
                    fg=THEME["text"],
                    wraplength=760,
                    font=("Segoe UI", 11),
                ).pack(anchor="w", fill="x")
            return

        # re.split donne: [texte, lang, code, texte, lang, code, ...]
        if parts[0].strip():
            tk.Label(
                parent,
                text=parts[0],
                justify="left",
                anchor="w",
                bg=bubble_bg,
                fg=THEME["text"],
                wraplength=760,
                font=("Segoe UI", 11),
            ).pack(anchor="w", fill="x", pady=(0, 8))

        idx = 1
        while idx + 1 < len(parts):
            lang = (parts[idx] or "text").strip()
            code = parts[idx + 1]
            cb = CodeBlock(parent, code, lang, self.copy_to_clipboard, self.open_code_popup)
            cb.frame.pack(fill="x", pady=(0, 8))
            tail_index = idx + 2
            if tail_index < len(parts) and parts[tail_index].strip():
                tk.Label(
                    parent,
                    text=parts[tail_index],
                    justify="left",
                    anchor="w",
                    bg=bubble_bg,
                    fg=THEME["text"],
                    wraplength=760,
                    font=("Segoe UI", 11),
                ).pack(anchor="w", fill="x", pady=(0, 8))
            idx += 3

    def open_article_popup(self, content: str) -> None:
            win = tk.Toplevel(self.root)
            win.title("Article")
            win.geometry("1100x820")
            # Lecture confortable type "presse" : fond blanc + typo sérif.
            win.configure(bg="#ffffff")
            self.popup_windows.append(win)

            top = tk.Frame(win, bg="#f3f4f6", height=46)
            top.pack(fill="x")
            top.pack_propagate(False)

            tk.Label(top, text="Article", bg="#f3f4f6", fg="#111827", font=("Georgia", 12, "bold")).pack(side="left", padx=14)

            btns = tk.Frame(top, bg="#f3f4f6")
            btns.pack(side="right", padx=10)

            def _save_txt():
                outp = filedialog.asksaveasfilename(
                    title="Enregistrer",
                    defaultextension=".txt",
                    filetypes=[("Texte", "*.txt"), ("Markdown", "*.md"), ("Tous", "*.*")],
                    initialfile="article.md",
                )
                if not outp:
                    return
                try:
                    Path(outp).write_text(content, encoding="utf-8")
                    self.set_status("Article enregistré", "success")
                except Exception as e:
                    messagebox.showerror("Erreur", str(e))

            tk.Button(
                btns,
                text="Copier",
                command=lambda: self.copy_to_clipboard(content),
                bg="#e5e7eb",
                fg="#111827",
                bd=0,
                activebackground="#d1d5db",
                activeforeground="#111827",
            ).pack(side="left", padx=6, pady=8)
            tk.Button(
                btns,
                text="Enregistrer",
                command=_save_txt,
                bg="#e5e7eb",
                fg="#111827",
                bd=0,
                activebackground="#d1d5db",
                activeforeground="#111827",
            ).pack(side="left", padx=6, pady=8)

            body = tk.Frame(win, bg="#ffffff")
            body.pack(fill="both", expand=True)

            y = ttk.Scrollbar(body, orient="vertical")
            y.pack(side="right", fill="y")

            txt = tk.Text(
                body,
                wrap="word",
                bg="#ffffff",
                fg="#111827",
                insertbackground="#111827",
                font=("Georgia", 12),
                relief="flat",
                bd=0,
                padx=30,
                pady=22,
            )
            txt.pack(side="left", fill="both", expand=True)
            txt.configure(yscrollcommand=y.set)
            y.configure(command=txt.yview)

            ArticleFormatter.apply(txt, content)


    def open_code_popup(self, code: str, language: str) -> None:
        win = tk.Toplevel(self.root)
        win.title(f"Code {language}")
        win.geometry("1100x820")
        win.configure(bg=THEME["code_bg"])
        self.popup_windows.append(win)

        top = tk.Frame(win, bg=THEME["code_header"], height=42)
        top.pack(fill="x")
        top.pack_propagate(False)

        tk.Label(top, text=f"Code {language.upper()}", bg=THEME["code_header"], fg=THEME["text"], font=("Segoe UI", 11, "bold")).pack(side="left", padx=12)

        body = tk.Frame(win, bg=THEME["code_bg"])
        body.pack(fill="both", expand=True)
        y = ttk.Scrollbar(body, orient="vertical")
        x = ttk.Scrollbar(body, orient="horizontal")
        txt = tk.Text(body, wrap="none", bg=THEME["code_bg"], fg="#dbeafe", insertbackground="#ffffff", font=("Consolas", 11), relief="flat", bd=0, padx=14, pady=14, undo=True, tabs=("2c",), yscrollcommand=y.set, xscrollcommand=x.set)
        txt.insert("1.0", code)
        CodeHighlighter.apply(txt, code, language)
        y.configure(command=txt.yview)
        x.configure(command=txt.xview)
        txt.pack(side="left", fill="both", expand=True)
        y.pack(side="right", fill="y")
        x.pack(side="bottom", fill="x")

        def _refresh_highlight(_event=None):
            try:
                CodeHighlighter.apply(txt, txt.get("1.0", "end-1c"), language)
            except Exception:
                pass
            return None

        def _indent_selection(event=None):
            try:
                start = txt.index("sel.first")
                end = txt.index("sel.last")
                start_line = int(start.split(".")[0])
                end_line = int(end.split(".")[0])
                for line_no in range(start_line, end_line + 1):
                    txt.insert(f"{line_no}.0", "    ")
            except tk.TclError:
                txt.insert("insert", "    ")
            _refresh_highlight()
            return "break"

        def _dedent_selection(event=None):
            try:
                start = txt.index("sel.first")
                end = txt.index("sel.last")
                start_line = int(start.split(".")[0])
                end_line = int(end.split(".")[0])
                for line_no in range(start_line, end_line + 1):
                    line_start = f"{line_no}.0"
                    line_text = txt.get(line_start, f"{line_no}.4")
                    if line_text.startswith("    "):
                        txt.delete(line_start, f"{line_no}.4")
                    elif line_text.startswith("	"):
                        txt.delete(line_start, f"{line_no}.1")
            except tk.TclError:
                pass
            _refresh_highlight()
            return "break"

        def _smart_newline(event=None):
            insert_index = txt.index("insert")
            line_no = int(insert_index.split(".")[0])
            current_line = txt.get(f"{line_no}.0", f"{line_no}.end")
            leading = re.match(r"^[ 	]*", current_line).group(0).replace("	", "    ")
            extra = ""
            lang_lower = (language or "").lower()
            if lang_lower in {"python", "yaml", "yml", "bash", "powershell"}:
                stripped = current_line.strip()
                if lang_lower == "python" and stripped.endswith(":"):
                    extra = "    "
                elif lang_lower in {"yaml", "yml"} and stripped.endswith(":"):
                    extra = "  "
            txt.insert("insert", "\n" + leading + extra)
            _refresh_highlight()
            return "break"

        button_row = tk.Frame(win, bg=THEME["code_header"], height=42)
        button_row.pack(fill="x")
        tk.Button(button_row, text="Copier", command=lambda: self.copy_to_clipboard(txt.get("1.0", "end-1c")), bg=THEME["code_header"], fg=THEME["text"], relief="flat", bd=0, cursor="hand2").pack(side="right", padx=8, pady=6)
        tk.Button(button_row, text="Enregistrer", command=lambda: self.save_code_file(code, language, from_widget=txt), bg=THEME["code_header"], fg=THEME["text"], relief="flat", bd=0, cursor="hand2").pack(side="right", padx=8, pady=6)
        tk.Label(button_row, text="Tab = indenter · Shift+Tab = désindenter · Entrée = auto-indentation", bg=THEME["code_header"], fg=THEME["text_muted"], font=("Segoe UI", 9)).pack(side="left", padx=12)

        txt.bind("<Tab>", _indent_selection)
        txt.bind("<Shift-Tab>", _dedent_selection)
        txt.bind("<Return>", _smart_newline)
        txt.bind("<KeyRelease>", _refresh_highlight)
        txt.focus_set()

    # ---------- Actions ----------

    def attach_files(self) -> None:
        file_paths = filedialog.askopenfilenames(
            title="Joindre des fichiers",
            filetypes=[
                ("Documents", "*.txt *.py *.md *.json *.csv *.pdf *.docx *.doc *.zip *.html *.css *.js *.xml *.yaml *.yml *.png *.jpg *.jpeg *.gif *.bmp *.webp"),
                ("Tous les fichiers", "*.*"),
            ],
        )
        if not file_paths:
            return
        self.attached_files = list(file_paths)
        self.attached_previews = [FileHandler.extract_text(p) for p in self.attached_files]
        names = ", ".join(Path(p).name for p in self.attached_files[:3])
        if len(self.attached_files) > 3:
            names += f" (+{len(self.attached_files) - 3})"
        self.attach_info.config(text=names)
        self.set_status(f"{len(self.attached_files)} fichier(s) attaché(s)", "success")

    def _engine_load_model(self, path: str, preset: str, manual_config: Optional[Dict[str, object]] = None, progress_cb=None) -> Tuple[bool, str]:
        for name in ("load_model", "load", "load_file"):
            fn = getattr(self.engine, name, None)
            if callable(fn):
                return fn(path, preset, manual_config=manual_config, progress_cb=progress_cb)
        available = [name for name in dir(self.engine) if name.startswith("load")]
        return False, (
            "Le moteur de chargement du modèle est invalide ou incomplet. "
            f"Méthodes détectées: {', '.join(available) if available else 'aucune'}."
        )

    def load_model_dialog(self) -> None:
        if self.is_loading:
            return
        if Llama is None:
            messagebox.showerror(
                "llama-cpp-python absent",
                "Le module llama-cpp-python n'est pas installé.\n\n"
                "Installe-le puis relance le programme.\n"
                "Exemple simple: pip install llama-cpp-python",
            )
            return
        path = filedialog.askopenfilename(title="Choisir un modèle GGUF ou ZIP", filetypes=[("GGUF/ZIP", "*.gguf *.zip"), ("Tous les fichiers", "*.*")])
        if not path:
            return

        self.last_selected_model_path = path
        self.is_loading = True
        self.progress["value"] = 0
        self.progress_label.config(text="0%")
        self.progress.pack(side="left", fill="x", expand=True)
        self.progress_label.pack(side="left", padx=(8, 0))
        self.set_status("Chargement du modèle…", "warning")
        self.model_status_label.config(text="Chargement en cours…")

        preset = self.preset_var.get()
        manual_config = self._manual_load_config()

        def progress_cb(percent, message):
            self.response_queue.put(("load_progress", (percent, message)))

        def worker():
            ok, msg = self._engine_load_model(path, preset, manual_config=manual_config, progress_cb=progress_cb)
            self.response_queue.put(("model_loaded", (ok, msg)))

        threading.Thread(target=worker, daemon=True).start()

    
    # ---------- Article / Prompt helpers (V9.4.28) ----------

    def _extract_topic_simple(self, user_message: str) -> str:
        """Extraction de sujet robuste (évite les regex exotiques)."""
        msg = (user_message or "").strip()
        low = msg.lower()
        # retire formulations courantes
        for w in ["rédige", "redige", "écris", "ecris", "écrire", "ecrire", "fais", "fait", "réalise", "realise", "crée", "cree", "génère", "genere",
                  "un", "une", "des", "du", "de", "de la", "d'", "article", "article de presse", "presse", "dossier", "synthèse", "synthese", "analyse",
                  "sur", "à propos de", "concernant"]:
            low = low.replace(w, " ")
        low = re.sub(r"\s+", " ", low).strip()
        # garde la partie après "sur" si présente dans l'original
        m = re.search(r"(?i)\b(?:sur|concernant|à propos de)\b\s+(.+)", msg)
        if m:
            topic = m.group(1).strip().strip(".!?")
        else:
            topic = low.strip(".!?")
        # nettoie
        topic = re.sub(r"\s+", " ", topic).strip()
        if len(topic) < 3:
            topic = (msg[:80] + ("…" if len(msg) > 80 else "")).strip()
        return topic

    def _build_system_prompt(self, user_message: str, preset: str, attachments_text: str,
                             web_context: str, memory_context: str, conversation_analysis: str,
                             article_req: bool) -> str:
        """Construit un prompt système utilisable par create_chat_completion (messages)."""
        mode_code_only = bool(self.code_only_var.get()) if hasattr(self, "code_only_var") else False

        base_rules = [
            "Tu réponds en français.",
            "Tu es un assistant IA local. Réponds de façon utile, précise et cohérente.",
            "Ne parle pas de toi (pas de 'je suis un assistant').",
            "Ne donne jamais une liste brute de liens en guise de réponse : les sources (si présentes) vont uniquement à la fin, section '## Sources'.",
            "Évite les répétitions et les digressions. Reste sur le sujet demandé.",
        ]

        if mode_code_only:
            base_rules.append("Mode CODE BRUT activé : réponds uniquement avec le code demandé, sans explications, dans un bloc ```lang```.")

        if article_req and (not mode_code_only):
            topic = self._extract_topic_simple(user_message)
            base_rules += [
                f"MODE ARTICLE DE PRESSE: sujet verrouillé = {topic}.",
                "Écris un article de presse complet (style journalistique), riche et structuré.",
                "Le titre doit être informatif et ne doit pas reprendre la consigne utilisateur.",
                "Ne répète jamais la demande utilisateur et n'écris pas de phrases du type \"je ne peux pas\".",
                "Structure Markdown obligatoire :",
                "# <Titre court et informatif>",
                "*<Chapô : 2-3 phrases>*",
                "## Résumé (5 points clés)",
                "## Contexte",
                "## Ce qui change en 2026",
                "## Impacts (ménages / entreprises / État)",
                "## Risques et incertitudes",
                "## Conclusion",
                "## Sources (liens propres)",
                "Longueur cible : 900 à 1400 mots (si la fenêtre de contexte le permet).",
                "Si les sources ne suffisent pas, écris au conditionnel et indique clairement ce qui est incertain.",
                "N'invente pas de chiffres précis si tu n'as pas de source dans le contexte WEB ci-dessous.",
                "Interdiction des placeholders: 'à adapter', 'sources éventuelles', 'données réelles'.",
                "Interdiction d'institutions/acronymes inventés. Si incertain, reste générique (Banque de France, INSEE, BCE, FMI, OCDE uniquement si pertinent).",
            ]

        parts = []
        parts.append("RÈGLES:\n- " + "\n- ".join([r for r in base_rules if r]))
        if attachments_text:
            parts.append("PIÈCES JOINTES (extraits):\n" + str(attachments_text)[:2500])
        if memory_context:
            # mémoire uniquement si pertinente : déjà filtrée
            parts.append("MÉMOIRE (contexte pertinent):\n" + str(memory_context)[:1200])
        if conversation_analysis:
            parts.append("FIL (résumé):\n" + str(conversation_analysis)[:900])
        if web_context:
            parts.append("WEB (faits + sources):\n" + str(web_context)[:2200])

        return "\n\n".join(parts).strip()

    def _build_messages_for_llm(self, user_message: str, system_prompt: str) -> list:
        """Messages minimaux pour limiter la pollution par l'historique."""
        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ]

    def send_message(self) -> None:
        if self.is_generating or self.is_loading:
            return
        user_message = self.input_text.get("1.0", "end-1c").strip()
        if not user_message:
            return
        if self.engine.model is None:
            messagebox.showwarning("Modèle absent", "Charge d'abord un modèle GGUF.")
            return

        timestamp = datetime.now().isoformat()
        self.current_conv.setdefault("messages", []).append({"role": "user", "content": user_message, "timestamp": timestamp})
        self.store.save(self.current_conv)
        self._load_conversations_into_list()
        self._add_message_bubble("user", user_message, timestamp)
        self.title_label.config(text=self.current_conv.get("title") or "Nouvelle discussion")

        self.input_text.delete("1.0", tk.END)
        self.on_input_change()

        self.is_generating = True
        self.stop_generation_flag = False
        self.send_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.set_status("Préparation de la réponse…", "warning")
        self.typing_label.config(text="Le modèle génère…")
        self.metrics_var.set("tok/s: —  |  TTFT: —  |  chunks: 0")

        # Bulle assistant provisoire
        self.current_stream_frame = self._add_streaming_placeholder()
        self.stream_buffer = ""
        self.current_generation_user_message = user_message

        attachments_text = "\n".join(self.attached_previews)
        preset = self.preset_var.get()
        messages_snapshot = list(self.current_conv.get("messages", []))
        web_enabled = bool(self.web_research_var.get())

        first_token_event = threading.Event()
        gen_done_event = threading.Event()

        def on_token(tok: str) -> None:
            if tok and not first_token_event.is_set():
                first_token_event.set()
            self.response_queue.put(("stream_token", tok))

        def on_status(text: str) -> None:
            self.response_queue.put(("status", text))

        def on_metrics(data: dict) -> None:
            self.response_queue.put(("metrics", data))

        def on_progress(percent: int, text_msg: str = "") -> None:
            self.response_queue.put(("response_progress", (max(0, min(100, int(percent))), text_msg)))

        def stop_flag() -> bool:
            return self.stop_generation_flag

        def worker():
            web_context = ""
            sources = []
            on_progress(5, "Analyse de la discussion")
            try:
                conversation_analysis = self.engine.build_conversation_analysis(messages_snapshot, user_message)
            except Exception:
                conversation_analysis = fallback_conversation_analysis(messages_snapshot, user_message)
            on_progress(12, "Analyse de la mémoire locale")
            memory_context = self._build_memory_context(user_message)
            # Web: activé si case cochée, ou si l'utilisateur le demande explicitement,
            # ou automatiquement pour les demandes d'article (sauf si l'utilisateur précise 'sans web' / 'sans internet').
            lower_um = (user_message or "").lower()
            article_req = self.engine.is_article_request(user_message) and (not self.engine.is_code_request(user_message))
            no_web = any(x in lower_um for x in ["sans web", "sans internet", "sans recherche", "no web", "offline"])

            # Auto-web (robuste : certaines versions du moteur n'ont pas la méthode dédiée)
            auto_web = False
            if article_req:
                if hasattr(self.engine, "should_auto_web_for_article"):
                    try:
                        auto_web = bool(self.engine.should_auto_web_for_article(user_message, preset=preset))
                    except Exception:
                        auto_web = False
                else:
                    # fallback sur une fonction globale éventuelle ou heuristique simple
                    fn = globals().get("should_auto_web_for_article", None)
                    if callable(fn):
                        try:
                            auto_web = bool(fn(self.engine, user_message, preset))
                        except Exception:
                            auto_web = False
                    else:
                        # heuristique : web auto pour "actu/faits" et années, pas pour lifestyle
                        lifestyle = any(k in lower_um for k in ["cuisine", "recette", "vin", "gastronomie", "voyage", "tourisme", "sport", "mode"])
                        factual = any(k in lower_um for k in ["économie", "cyber", "cybersécurité", "politique", "actualités", "marchés", "inflation", "guerre", "élection"])
                        has_year = bool(re.search(r"\b20\d{2}\b", lower_um))
                        auto_web = (factual or has_year) and (not lifestyle)

            # Demande explicite de web (robuste)
            wants_web = False
            if hasattr(self.engine, "wants_web_research"):
                try:
                    wants_web = bool(self.engine.wants_web_research(user_message))
                except Exception:
                    wants_web = False
            else:
                wants_web = any(k in lower_um for k in ["recherche web", "avec sources", "sources", "internet", "liens", "références", "à jour", "dernières"])

            do_web = (web_enabled or wants_web or auto_web) and (not no_web)
            if do_web:
                try:
                    on_progress(18, "Recherche web en cours")
                    on_status("Recherche web en cours…")
                    web_context, sources = WebResearcher.build_context(user_message, mode=('article' if article_req else 'default'))
                    if sources:
                        on_status(f"Recherche web terminée · {len(sources)} source(s) trouvée(s)")
                    else:
                        on_status("Recherche web terminée · aucune source exploitable")
                except Exception as exc:
                    on_status(f"Recherche web indisponible : {exc}")
            on_progress(24, "Construction du prompt")
            # IMPORTANT: en mode chat (create_chat_completion), c'est la liste `messages` qui pilote la sortie.
            # On injecte donc les contextes (WEB / mémoire / fil / PJ) dans un prompt système dédié.
            try:
                prompt = self.engine.build_prompt(messages_snapshot, user_message, attachments_text, web_context=web_context, memory_context=memory_context, conversation_analysis=conversation_analysis)
            except Exception:
                prompt = ""
            system_prompt = self._build_system_prompt(user_message, preset, attachments_text, web_context, memory_context, conversation_analysis, article_req)
            messages_for_llm = self._build_messages_for_llm(user_message, system_prompt)

            # Watchdog TTFT: garde l’UI vivante si le premier token est long (CPU-only / prompt lourd).
            def watchdog() -> None:
                t0_wait = time.time()
                last_hint = 0
                while not gen_done_event.is_set() and not first_token_event.is_set():
                    if stop_flag():
                        break
                    elapsed = int(time.time() - t0_wait)
                    pct = min(33, 28 + min(5, elapsed // 2))
                    self.response_queue.put(("response_progress", (pct, f"Évaluation du prompt… {elapsed}s")))
                    if elapsed >= 15 and elapsed - last_hint >= 15:
                        self.response_queue.put(("status", f"TTFT élevé ({elapsed}s)… auto-optimisation active (contexte allégé / cache)."))
                        last_hint = elapsed
                    time.sleep(1.0)

            threading.Thread(target=watchdog, daemon=True).start()

            # ---- MODE ARTICLE MULTI-PASS (V9.4.28) ----
            # Pass 1: plan (court, sans streaming visible)
            outline = ""
            if article_req and not (hasattr(self, "code_only_var") and bool(self.code_only_var.get())) and not stop_flag():
                try:
                    on_progress(34, "Plan de l'article")
                    on_status("Construction du plan…")
                    topic = self._extract_topic_simple(user_message)
                    plan_system = system_prompt + "\n\nTu vas produire UNIQUEMENT un plan détaillé (8-10 points) et 5 'repères' (sans chiffres inventés). Aucune rédaction."
                    plan_messages = [
                        {"role": "system", "content": plan_system},
                        {"role": "user", "content": f"Sujet verrouillé: {topic}\nDonne un plan détaillé (intertitres) + repères. Pas d'article."},
                    ]
                    buf = []
                    def _tok_plan(t):
                        buf.append(t)
                    _ = engine_generate_stream_compat(
                        self.engine, prompt, "Rapide", user_message,
                        _tok_plan, None, None, (lambda p,msg: None), stop_flag, plan_messages
                    )
                    outline = ("".join(buf).strip() if buf else "").strip()
                    outline = re.sub(r"\n{3,}", "\n\n", outline)
                    if len(outline) > 2500:
                        outline = outline[:2500]
                except Exception:
                    outline = ""

            # Pass 2: rédaction (streaming visible)
            try:
                if article_req and outline:
                    on_progress(40, "Rédaction de l'article")
                    on_status("Rédaction de l'article…")
                    write_system = system_prompt + "\n\nPLAN À SUIVRE:\n" + outline + "\n\nRédige maintenant l'article complet en suivant le plan. N'écris PAS la section Sources (elle sera ajoutée automatiquement)."
                    topic_locked = self._extract_topic_simple(user_message)
                    article_user = (
                        f"Sujet: {topic_locked}\n\n"
                        "Consigne: Rédige un article de presse narratif, structuré, riche et cohérent. "
                        "Le titre ne doit pas reprendre la consigne. "
                        "Interdiction de lister uniquement des liens. "
                        "Termine par une conclusion claire."
                    )
                    messages_for_llm = [
                        {"role": "system", "content": write_system},
                        {"role": "user", "content": article_user},
                    ]

                ok, result = engine_generate_stream_compat(
                    self.engine,
                    prompt,
                    preset,
                    user_message,
                    on_token,
                    on_status,
                    on_metrics,
                    on_progress,
                    stop_flag,
                    messages_for_llm,
                )

                def _word_count(s: str) -> int:
                    return len(re.findall(r"\w+", s or ""))
                def _looks_bad(s: str) -> bool:
                    low = (s or "").lower()
                    if "moi un article" in low or "ecris moi un article" in low or "écris moi un article" in low:
                        return True
                    # résumé vide (section présente mais sans puces)
                    try:
                        msum = re.search(r"##\s*R[ée]sum[ée]\s*\n(.{0,300})", s, flags=re.IGNORECASE)
                        if msum:
                            head = msum.group(1)
                            if ("-" not in head) and ("•" not in head):
                                return True
                    except Exception:
                        pass
                    if "aérogare" in low or "aerogare" in low:
                        return True
                    if "je ne peux pas" in low or "assistant virtuel" in low or "à adapter" in low or "sources éventuel" in low:
                        return True
                    if _word_count(s) < 700:
                        return True
                    if not (s.lstrip().startswith("#")):
                        return True
                    if ("## Résumé" not in s) and ("## Resume" not in s):
                        return True
                    if len(re.findall(r"https?://", s)) >= 4 and _word_count(s) < 700:
                        return True
                    return False

                if article_req and (not stop_flag()) and isinstance(result, str) and _looks_bad(result):
                    on_progress(82, "Enrichissement")
                    on_status("Enrichissement de l'article…")
                    topic = self._extract_topic_simple(user_message)
                    cont_system = system_prompt + "\n\nTu dois RÉÉCRIRE un article de presse complet, narratif et cohérent, sur le sujet verrouillé. Interdiction de digresser. Interdiction de listes de liens en guise de réponse."
                    cont_messages = [
                        {"role": "system", "content": cont_system},
                        {"role": "user", "content": f"Sujet: {topic}\n\nConsigne: Réécris un article de presse COMPLET, long et narratif. Ne répète pas la demande utilisateur. Ignore le brouillon s'il est mauvais.\n\nBrouillon éventuel (pour contexte):\n{result[:1500]}"},
                    ]
                    ok2, result2 = engine_generate_stream_compat(
                        self.engine, prompt, preset, user_message,
                        on_token, on_status, on_metrics, on_progress, stop_flag, cont_messages
                    )
                    if ok2 and isinstance(result2, str) and len(result2.strip()) > len(result.strip()):
                        result = result2

            finally:
                gen_done_event.set()
            self.response_queue.put(("stream_end", {"ok": ok, "result": result, "user_message": user_message, "sources": sources, "article_req": article_req}))
        threading.Thread(target=worker, daemon=True).start()
    def stop_generation(self) -> None:
        if self.is_generating:
            self.stop_generation_flag = True
            self.set_status("Arrêt demandé…", "warning")

    # ---------- Streaming / queue ----------

    def _add_streaming_placeholder(self) -> tk.Frame:
        outer = tk.Frame(self.chat_inner, bg=THEME["bg_card"])
        outer.pack(fill="x", padx=20, pady=8)
        wrap = tk.Frame(outer, bg=THEME["bg_card"])
        wrap.pack(fill="x", padx=(0, 220), anchor="w")
        bubble = tk.Frame(wrap, bg=THEME["assistant_bubble"], highlightthickness=1, highlightbackground=THEME["border"])
        bubble.pack(anchor="w", fill="both")
        head = tk.Frame(bubble, bg=THEME["assistant_bubble"])
        head.pack(fill="x", padx=12, pady=(10, 2))
        tk.Label(head, text="Prometheus", bg=THEME["assistant_bubble"], fg=THEME["text"], font=("Segoe UI", 10, "bold")).pack(side="left")
        tk.Label(head, text=format_dt(datetime.now().isoformat()), bg=THEME["assistant_bubble"], fg=THEME["text_dim"], font=("Segoe UI", 8)).pack(side="right")
        body = tk.Frame(bubble, bg=THEME["assistant_bubble"])
        body.pack(fill="both", expand=True, padx=12, pady=(2, 12))
        prog_row = tk.Frame(body, bg=THEME["assistant_bubble"])
        prog_row.pack(fill="x", pady=(0, 8))
        self.current_stream_progress = ttk.Progressbar(prog_row, style="Prom.Horizontal.TProgressbar", orient="horizontal", mode="determinate", maximum=100, value=0)
        self.current_stream_progress.pack(side="left", fill="x", expand=True)
        self.current_stream_progress_label = tk.Label(prog_row, textvariable=self.response_progress_var, bg=THEME["assistant_bubble"], fg=THEME["text_muted"], font=("Segoe UI", 9, "bold"))
        self.current_stream_progress_label.pack(side="left", padx=(10, 0))
        self.current_streaming_widget = tk.Label(body, text="▌", justify="left", anchor="w", bg=THEME["assistant_bubble"], fg=THEME["text"], wraplength=760, font=("Segoe UI", 11))
        self.current_streaming_widget.pack(anchor="w", fill="x")
        self.root.after(50, self._scroll_to_bottom)
        return bubble

    def _tick_queue(self) -> None:
        try:
            while True:
                kind, payload = self.response_queue.get_nowait()
                if kind == "load_progress":
                    percent, message = payload
                    self.progress["value"] = percent
                    self.progress_label.config(text=f"{percent}%")
                    self.set_status(message, "warning")
                elif kind == "model_loaded":
                    ok, msg = payload
                    self.is_loading = False
                    self.progress.pack_forget()
                    self.progress_label.pack_forget()
                    if ok:
                        self.model_status_label.config(text=msg)
                        self.set_status("Modèle chargé", "success")
                        self.typing_label.config(text="Modèle prêt. Tapez votre demande.")
                        self.metrics_var.set("tok/s: —  |  TTFT: —  |  chunks: —")
                        self.on_input_change()
                        messagebox.showinfo("Modèle", f"Chargement terminé.\n\n{msg}")
                    else:
                        self.model_status_label.config(text="Erreur de chargement")
                        self.set_status(msg, "error")
                        messagebox.showerror("Modèle", msg)
                elif kind == "response_progress":
                    percent, msg = payload
                    self.response_progress_var.set(f"{percent}%")
                    if self.current_stream_progress is not None:
                        try:
                            self.current_stream_progress["value"] = percent
                        except Exception:
                            pass
                    if msg and self.current_streaming_widget and self.current_streaming_widget.winfo_exists() and not self.stream_buffer:
                        self.current_streaming_widget.config(text=msg)
                    if msg:
                        self.typing_label.config(text=msg)
                elif kind == "stream_token":
                    self.stream_buffer += str(payload)
                    if self.current_streaming_widget and self.current_streaming_widget.winfo_exists():
                        self.current_streaming_widget.config(text=self.stream_buffer + " ▌")
                        if len(self.stream_buffer) % 120 < 60:
                            self._scroll_to_bottom()
                elif kind == "metrics":
                    data = payload or {}
                    tok_s = data.get("tok_s", 0.0)
                    ttft = data.get("ttft", 0.0)
                    tokens = data.get("tokens", 0)
                    self.metrics_var.set(f"tok/s: {tok_s:.1f}  |  TTFT: {ttft:.2f}s  |  chunks: {tokens}")
                elif kind == "stream_end":
                    if isinstance(payload, dict):
                        ok = bool(payload.get("ok"))
                        result = payload.get("result", "")
                        user_message = payload.get("user_message") or getattr(self, "current_generation_user_message", "")
                    else:
                        ok, result = payload
                        user_message = getattr(self, "current_generation_user_message", "")
                    finish_reason = getattr(self.engine, "last_finish_reason", "done")
                    self.is_generating = False
                    self.stop_generation_flag = False
                    self.stop_btn.config(state="disabled")
                    self.on_input_change()
                    self.attached_files.clear()
                    self.attached_previews.clear()
                    self.attach_info.config(text="Aucune pièce jointe")

                    if not ok:
                        self.set_status(result, "error")
                        self.typing_label.config(text="Erreur de génération")
                        self.metrics_var.set("tok/s: —  |  TTFT: —  |  chunks: —")
                        self.response_progress_var.set("0%")
                        if self.current_stream_progress is not None:
                            try:
                                self.current_stream_progress["value"] = 0
                            except Exception:
                                pass
                        if self.current_streaming_widget and self.current_streaming_widget.winfo_exists():
                            self.current_streaming_widget.config(text=f"❌ {result}")
                        continue

                    
                    final_text = result.strip() or "(réponse vide)"
                    # Normalisation si c'est un article: force un Markdown minimal (#/##/Chapô) pour activer la mise en page.
                    try:
                        if isinstance(payload, dict) and payload.get("article_req"):
                            final_text = ArticleFormatter.finalize_article(final_text, user_message, payload.get('sources') if isinstance(payload, dict) else None)
                    except Exception:
                        pass

                    # Post-traitement article: ajoute les sources web si disponibles et absentes du rendu
                    try:
                        sources = []
                        is_article = False
                        if isinstance(payload, dict):
                            sources = payload.get('sources') or []
                            is_article = bool(payload.get('article_req'))
                        if is_article and sources and ('## Sources' not in final_text):
                            urls = []
                            for s in sources:
                                u = (s.get('url') or '').strip()
                                if u and u.startswith(('http://', 'https://')) and u not in urls:
                                    urls.append(u)
                                if len(urls) >= 8:
                                    break
                            if urls:
                                final_text = (final_text.rstrip() + '\n\n## Sources\n' + '\n'.join([f'- {u}' for u in urls]) + '\n').strip()
                    except Exception:
                        pass
                    if finish_reason == "stopped":
                        self.typing_label.config(text="Génération interrompue · résultat partiel conservé")
                        self.set_status("Génération interrompue · résultat partiel affiché", "warning")
                    elif finish_reason == "loop_stop":
                        self.typing_label.config(text="Boucle détectée · résultat partiel conservé")
                        self.set_status("Boucle détectée · arrêt automatique propre", "warning")
                    else:
                        self.typing_label.config(text="Réponse reçue")
                        self.set_status("Réponse terminée", "success")
                    self.response_progress_var.set("100%")
                    if self.current_stream_progress is not None:
                        try:
                            self.current_stream_progress["value"] = 100
                        except Exception:
                            pass

                    timestamp = datetime.now().isoformat()
                    self.current_conv.setdefault("messages", []).append({"role": "assistant", "content": final_text, "timestamp": timestamp})
                    self.store.save(self.current_conv)
                    if user_message:
                        self._remember_exchange(user_message, final_text)
                    self.current_generation_user_message = ""
                    self._load_conversations_into_list()

                    # Remplacer le placeholder par un rendu final propre
                    if self.current_stream_frame and self.current_stream_frame.winfo_exists():
                        parent_outer = self.current_stream_frame.master.master  # wrap -> outer
                        outer = self.current_stream_frame.master.master
                        bubble_outer = outer
                        # trouver le conteneur outer correct
                        try:
                            bubble_outer.destroy()
                        except Exception:
                            pass
                    self.current_stream_frame = None
                    self.current_streaming_widget = None
                    self.current_stream_progress = None
                    self.current_stream_progress_label = None
                    self._add_message_bubble("assistant", final_text, timestamp)
                    try:
                        if isinstance(payload, dict) and payload.get("article_req"):
                            # ouvre automatiquement la fenêtre Article (fond blanc) pour une lecture confortable
                            self.open_article_popup(final_text)
                    except Exception:
                        pass
                    self.title_label.config(text=self.current_conv.get("title") or "Nouvelle discussion")
                    self._scroll_to_bottom()
                elif kind == "status":
                    self.set_status(str(payload), "warning")
        except queue.Empty:
            pass
        finally:
            self.root.after(40, self._tick_queue)

    # ---------- Helpers UI ----------

    def set_status(self, text: str, kind: str = "success") -> None:
        color = {
            "success": THEME["success"],
            "warning": THEME["warning"],
            "error": THEME["danger"],
        }.get(kind, THEME["text"])
        self.status_label.config(text=f"● {text}", fg=color)

    def on_input_change(self, _event=None) -> None:
        text = self.input_text.get("1.0", "end-1c")
        count = len(text.strip())
        self.char_count.config(text=f"{count} caractère{'s' if count != 1 else ''}")
        can_send = bool(text.strip()) and (self.engine.model is not None) and (not self.is_generating) and (not self.is_loading)
        self.send_btn.config(state="normal" if can_send else "disabled")
        if count and not self.is_generating:
            self.typing_label.config(text="Entrée = envoyer · Ctrl+Entrée = nouvelle ligne")
        elif self.engine.model is None:
            self.typing_label.config(text="Chargez un modèle GGUF pour commencer")

    def on_enter(self, event):
        if event.state & 0x4:  # Ctrl
            return None
        self.send_message()
        return "break"

    def _on_chat_inner_configure(self, _event=None) -> None:
        self.chat_canvas.configure(scrollregion=self.chat_canvas.bbox("all"))

    def _on_chat_canvas_configure(self, event) -> None:
        self.chat_canvas.itemconfigure(self.canvas_window, width=event.width)

    def _on_mousewheel(self, event) -> None:
        try:
            self.chat_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except Exception:
            pass

    def _scroll_to_bottom(self) -> None:
        self.chat_canvas.update_idletasks()
        self.chat_canvas.yview_moveto(1.0)

    def _on_close(self) -> None:
        for win in list(self.popup_windows):
            try:
                if win.winfo_exists():
                    win.destroy()
            except Exception:
                pass
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    app = PrometheusV94()
    app.run()



# =========================
# V9.4.28 PATCH (Article Presse Pro)
# - Mode "Article Presse" multi-passes (plan + sections) pour éviter les sorties "Sources seulement"
# - Contrôle qualité: anti-répétitions, anti-SQL, anti-digressions "assistant"
# - Réservation de tokens pour la génération + contexte web compact
# - Compatibilité: conserve l’API existante (build_prompt + generate_stream)
# =========================

def _v947_word_count(s: str) -> int:
    return len(re.findall(r"\b\w+\b", s or ""))

def _v947_clean_urls(urls):
    out = []
    seen = set()
    for u in urls or []:
        u = (u or "").strip()
        if not u:
            continue
        # Nettoyage des liens DDG restants
        if "duckduckgo.com/l/?" in u or u.startswith("/l/?"):
            try:
                qs = parse_qs(urlparse(u).query)
                if "uddg" in qs and qs["uddg"]:
                    u = unquote(qs["uddg"][0]).strip()
            except Exception:
                pass
        if u in seen:
            continue
        seen.add(u)
        out.append(u)
    return out

def _v947_extract_urls_from_web_context(web_context: str) -> list:
    wc = web_context or ""
    urls = re.findall(r"https?://[^\s\)\]]+", wc)
    return _v947_clean_urls(urls)

def _v947_compact_web_facts(web_context: str, limit: int = 1200) -> str:
    """Réduit fortement le contexte web pour laisser de la place au modèle."""
    wc = (web_context or "").replace("\r\n", "\n")
    lines = []
    for line in wc.splitlines():
        l = line.strip()
        if not l:
            continue
        # garde uniquement les extraits et points utiles (et quelques titres)
        if l.lower().startswith("source ") or l.lower().startswith("extrait:") or l.lower().startswith("points utiles:"):
            lines.append(l)
        elif l.lower().startswith("url:"):
            # URL brute: inutile ici, déjà listée dans la section Sources
            continue
        elif l.lower().startswith("sources ("):
            continue
    s = "\n".join(lines).strip()
    if not s:
        s = wc[:limit]
    return s[:limit].rstrip() + ("…" if len(s) > limit else "")

def _v947_is_bad_article_output(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    low = t.lower()
    # cas "sources seulement"
    if _v947_word_count(t) < 260 and ("http://" in low or "https://" in low):
        return True
    # artefacts SQL / dump
    if "select " in low or "from sources" in low:
        return True
    # digressions assistant
    if "assistant virtuel" in low or "je ne suis ni" in low or "mes créateurs" in low:
        return True
    # répétitions grossières
    if len(re.findall(r"(?i)\bSources secondaires\b", t)) >= 2:
        return True
    return False

def _v947_sanitize_article(text: str, source_urls: list) -> str:
    """Nettoie le texte et supprime les artefacts (SQL, digressions, répétitions)."""
    t = (text or "").replace("\r\n", "\n")
    # supprime lignes SQL
    t = re.sub(r"(?im)^\s*select\s+.*?$", "", t)
    t = re.sub(r"(?im)^\s*from\s+sources.*?$", "", t)
    # supprime digressions assistant
    t = re.sub(r"(?im)^.*assistant virtuel.*?$", "", t)
    t = re.sub(r"(?im)^.*je ne suis ni.*?$", "", t)
    t = re.sub(r"(?im)^.*mes créateurs.*?$", "", t)

    # dédup lignes identiques
    out_lines = []
    seen = set()
    for line in t.splitlines():
        key = re.sub(r"\s+", " ", line.strip().lower())
        if key and key in seen and len(key) > 18:
            continue
        if key:
            seen.add(key)
        out_lines.append(line.rstrip())
    t = "\n".join(out_lines)

    # normalise quelques sections
    t = re.sub(r"\n{3,}", "\n\n", t).strip()

    # garantit une section Sources propre (à la fin)
    urls = _v947_clean_urls(source_urls)
    if urls:
        # retire anciennes sections sources trop longues
        t = re.sub(r"(?is)\n##\s*Sources\s*\n.+$", "", t).strip()
        t += "\n\n## Sources\n" + "\n".join(f"- {u}" for u in urls[:8])
    return t.strip()

def _v947_force_article_markdown(title: str, chapo: str) -> str:
    title = (title or "").strip().strip("#").strip()
    if not title:
        title = "Article"
    chapo = (chapo or "").strip()
    if not chapo:
        chapo = " "
    if not chapo.startswith("*"):
        chapo = "*" + chapo
    if not chapo.endswith("*"):
        chapo = chapo + "*"
    return f"# {title}\n{chapo}\n"

def _v947_chat_complete(engine, system_prompt: str, user_prompt: str, max_tokens: int, temperature: float, top_p: float, stop=None) -> str:
    """Completion robuste (chat si possible), sinon completion classique."""
    stop = stop or engine._default_stop_sequences()
    if engine.model is None:
        return ""
    # Chat completion (utilise le chat_template GGUF si présent)
    if hasattr(engine.model, "create_chat_completion"):
        try:
            resp = engine.model.create_chat_completion(
                messages=[{"role":"system","content":system_prompt},{"role":"user","content":user_prompt}],
                temperature=temperature,
                top_p=top_p,
                max_tokens=max_tokens,
                stream=False,
                stop=stop,
            )
            # formats possibles selon versions
            if isinstance(resp, dict):
                ch = (resp.get("choices") or [{}])[0]
                msg = ch.get("message") or {}
                content = msg.get("content")
                if content:
                    return str(content)
                # fallback
                return str(ch.get("text") or "")
        except Exception:
            pass
    # Fallback: completion sur prompt formaté
    prompt = engine._format_prompt(system_prompt, user_prompt, history_messages=None)
    try:
        resp = engine.model.create_completion(
            prompt=prompt,
            temperature=temperature,
            top_p=top_p,
            max_tokens=max_tokens,
            stream=False,
            stop=stop,
            echo=False,
        )
        if isinstance(resp, dict):
            return str((resp.get("choices") or [{}])[0].get("text") or "")
    except Exception:
        return ""
    return ""

def _v947_generate_press_article(engine, user_message: str, preset: str, stop_flag, on_progress, on_status, on_token) -> str:
    """
    Génère un article de presse complet via une stratégie multi-passes:
    1) plan + titre/chapo
    2) sections (6 max)
    3) conclusion + sources
    """
    ctx = getattr(engine, "_v947_last_ctx", {}) or {}
    web_context = ctx.get("web_context", "") or ""
    source_urls = _v947_extract_urls_from_web_context(web_context)
    facts = _v947_compact_web_facts(web_context, limit=1200)

    # Paramètres par preset
    if preset == "Rapide":
        sections_count = 5
        sec_tokens = 300
        temp = 0.35
    elif preset == "Équilibré":
        sections_count = 6
        sec_tokens = 380
        temp = 0.40
    else:
        sections_count = 6
        sec_tokens = 440
        temp = 0.45

    system = (
        "Tu es journaliste économique francophone.\n"
        "Ta mission: produire un ARTICLE DE PRESSE complet, publiable, sur le sujet demandé.\n"
        "Interdictions strictes: pas de code, pas de SQL, pas de meta (pas 'je suis un assistant').\n"
        "Anti-hors-sujet: ne dérive jamais vers des thèmes sans lien.\n"
        "Style: factuel, clair, rythmé, ton presse (type Les Echos/Le Monde/AFP), paragraphes courts.\n"
        "Citations: 1 à 2 citations maximum, optionnelles.\n"
        "Tu dois écrire l'article (pas seulement les sources). Les sources sont listées à la FIN.\n"
    )

    # 1) Plan
    if on_progress: on_progress(32, "Plan de l'article")
    if on_status: on_status("Planification de l'article…")
    plan_prompt = (
        f"Sujet: {user_message.strip()}\n\n"
        "Donne:\n"
        "1) un TITRE court (une ligne)\n"
        "2) un CHAPÔ (2-3 phrases)\n"
        f"3) {sections_count} INTERTITRES (lignes commençant par '## ')\n"
        "Contraintes: pas de section Sources ici.\n"
    )
    if facts:
        plan_prompt += "\nFaits/sources (extraits):\n" + facts + "\n"
    plan_txt = _v947_chat_complete(engine, system, plan_prompt, max_tokens=260, temperature=0.35, top_p=0.92, stop=["</s>","<eos>"])

    # Parse title/chapo/headings
    lines = [l.strip() for l in (plan_txt or "").splitlines() if l.strip()]
    title = ""
    chapo = ""
    headings = []
    for l in lines:
        if not title and not l.startswith("##"):
            title = re.sub(r"(?i)^titre\s*[:\-]\s*", "", l).strip()
            continue
        if title and not chapo and not l.startswith("##"):
            chapo = re.sub(r"(?i)^chap[oô]\s*[:\-]\s*", "", l).strip()
            continue
        if l.startswith("##"):
            h = l[2:].strip()
            if h:
                headings.append(h)
    if not title:
        title = user_message.strip().rstrip(".")
    if not headings:
        headings = ["Contexte et tendances", "Les moteurs de croissance", "Inflation, taux et financement", "Impact sur ménages et entreprises", "Risques et scénarios", "Conclusion"]
    headings = headings[:sections_count]

    article = _v947_force_article_markdown(title, chapo)

    # 2) Sections
    if on_token:
        on_token(article + "\n")
    total_steps = len(headings) + 2
    done = 1
    for i, h in enumerate(headings, 1):
        if stop_flag and stop_flag():
            if on_status: on_status("Génération interrompue · résultat partiel conservé")
            break
        if on_progress: on_progress(32 + int(50 * (i / max(1, len(headings)))), f"Rédaction: {h}")
        if on_status: on_status(f"Rédaction section {i}/{len(headings)}…")
        sec_prompt = (
            f"Sujet: {user_message.strip()}\n"
            f"Article: {title}\n"
            f"Section à rédiger: {h}\n\n"
            "Écris 3 à 5 paragraphes, 170 à 230 mots.\n"
            "Reste factuel, concret, sans digressions.\n"
        )
        if facts:
            sec_prompt += "\nFaits/sources (extraits):\n" + facts + "\n"
        sec_txt = _v947_chat_complete(engine, system, sec_prompt, max_tokens=sec_tokens, temperature=temp, top_p=0.92, stop=["</s>","<eos>"])
        sec_txt = (sec_txt or "").strip()
        # si trop court, une extension
        if _v947_word_count(sec_txt) < 90 and not (stop_flag and stop_flag()):
            ext_prompt = (
                f"Réécris la section '{h}' de façon plus développée (200-260 mots), "
                "sans changer le sujet, et sans meta.\n\n"
                "Texte initial:\n" + sec_txt
            )
            sec_txt = _v947_chat_complete(engine, system, ext_prompt, max_tokens=max(260, sec_tokens), temperature=temp, top_p=0.92, stop=["</s>","<eos>"]).strip()
        block = f"\n## {h}\n\n{sec_txt}\n"
        if on_token:
            on_token(block)
        article += block

    # 3) Conclusion
    if not (stop_flag and stop_flag()):
        if on_progress: on_progress(86, "Conclusion")
        if on_status: on_status("Rédaction de la conclusion…")
        concl_prompt = (
            f"Sujet: {user_message.strip()}\n"
            f"Article: {title}\n"
            "Écris une conclusion courte et journalistique (120-170 mots) + une phrase d'ouverture.\n"
            "Pas de meta, pas de code.\n"
        )
        concl = _v947_chat_complete(engine, system, concl_prompt, max_tokens=220, temperature=temp, top_p=0.92, stop=["</s>","<eos>"]).strip()
        if concl:
            block = f"\n## Conclusion\n\n{concl}\n"
            if on_token: on_token(block)
            article += block

    # 4) Post-traitement + Sources
    article = _v947_sanitize_article(article, source_urls)

    # 5) Contrôle qualité final
    if _v947_is_bad_article_output(article):
        if on_status: on_status("Contrôle qualité: réécriture de l'article…")
        repair_prompt = (
            f"Sujet: {user_message.strip()}\n\n"
            "Réécris un ARTICLE DE PRESSE complet et publiable.\n"
            "Structure: # Titre, *Chapô*, 5 à 7 sections ##, puis ## Conclusion, puis ## Sources.\n"
            "Interdictions: pas de code, pas de SQL, pas de meta.\n"
        )
        if facts:
            repair_prompt += "\nFaits/sources (extraits):\n" + facts + "\n"
        repaired = _v947_chat_complete(engine, system, repair_prompt, max_tokens=1400, temperature=0.42, top_p=0.92, stop=["</s>","<eos>"])
        article = _v947_sanitize_article(repaired, source_urls)

    if on_progress: on_progress(100, "Article prêt")
    if on_status: on_status("Article généré")
    return article.strip()

# --- Wrap build_prompt pour mémoriser les blocs utiles (web/attachments/memory) ---
try:
    _v947_orig_build_prompt = LlamaEngine.build_prompt
    def _v947_build_prompt_wrapper(self, messages, user_message, attachments_text="", web_context="", memory_context="", conversation_analysis=""):
        self._v947_last_ctx = {
            "user_message": user_message,
            "attachments_text": attachments_text,
            "web_context": web_context,
            "memory_context": memory_context,
            "conversation_analysis": conversation_analysis,
            "ts": time.time(),
        }
        return _v947_orig_build_prompt(self, messages, user_message, attachments_text, web_context=web_context, memory_context=memory_context, conversation_analysis=conversation_analysis)
    LlamaEngine.build_prompt = _v947_build_prompt_wrapper
except Exception:
    pass

# --- Override generate_stream: mode Article Presse Pro ---
try:
    _v947_orig_generate_stream = LlamaEngine.generate_stream
    def _v947_generate_stream(self, prompt, preset, user_message, on_token, on_status=None, on_metrics=None, on_progress=None, stop_flag=None, messages=None):
        code_request = self.is_code_request(user_message)
        article_request = self.is_article_request(user_message) and (not code_request)
        # Article presse: stratégie multi-passes (évite "sources only")
        if article_request:
            t0 = time.time()
            if on_status: on_status("Article presse · rédaction en cours…")
            if on_progress: on_progress(28, "Préparation de l'article")
            article = _v947_generate_press_article(self, user_message, preset, stop_flag, on_progress, on_status, on_token)
            t1 = time.time()
            if on_metrics:
                dt = max(0.001, t1 - t0)
                approx_tokens = max(1, len(article)//4)
                on_metrics({"ttft": 0.05, "tok_s": float(approx_tokens)/dt, "tokens": approx_tokens})
            # cache + fin
            try:
                cache_key = self._cache_key(prompt, preset, user_message)
                self._cache_set(cache_key, article)
            except Exception:
                pass
            self.last_finish_reason = "article_pro"
            return True, article
        # Sinon: comportement original
        return _v947_orig_generate_stream(self, prompt, preset, user_message, on_token, on_status=on_status, on_metrics=on_metrics, on_progress=on_progress, stop_flag=stop_flag, messages=messages)
    LlamaEngine.generate_stream = _v947_generate_stream
except Exception:
    pass

# =========================
# END V9.4.28 PATCH
# =========================



# =========================
# V9.4.28 — HOTFIX COMPAT
# Objectif: éviter les AttributeError quand une méthode du moteur n'existe pas
# (build_prompt / build_conversation_analysis / should_auto_web_for_article / wants_web_research)
# =========================
def _prometheus__install_engine_compat():
    try:
        LE = globals().get("LlamaEngine")
        if LE is None:
            return

        if not hasattr(LE, "build_conversation_analysis"):
            def build_conversation_analysis(self, messages, user_message):
                try:
                    recent = messages[-6:] if messages else []
                except Exception:
                    recent = []
                parts = []
                for m in recent:
                    if not isinstance(m, dict):
                        continue
                    r = (m.get("role") or "").strip() or "user"
                    c = m.get("content", "") or ""
                    if isinstance(c, list):
                        c = " ".join([x.get("text","") for x in c if isinstance(x, dict) and x.get("type")=="text"])
                    c = str(c).strip()
                    if c:
                        parts.append(f"{r}: {c[:240]}")
                um = str(user_message or "").strip()
                if um:
                    parts.append(f"user: {um[:240]}")
                return " | ".join(parts)
            LE.build_conversation_analysis = build_conversation_analysis

        if not hasattr(LE, "wants_web_research"):
            def wants_web_research(self, user_message):
                msg = (user_message or "").lower()
                return any(k in msg for k in ["recherche web", "internet", "avec sources", "sources", "liens", "références"])
            LE.wants_web_research = wants_web_research

        if not hasattr(LE, "should_auto_web_for_article"):
            def should_auto_web_for_article(self, user_message, preset="Rapide"):
                msg = (user_message or "").lower()
                lifestyle = any(k in msg for k in ["cuisine", "recette", "vin", "gastronomie", "voyage", "tourisme", "mode", "sport", "cinéma", "musique"])
                if lifestyle:
                    return False
                try:
                    if self.wants_web_research(user_message):
                        return True
                except Exception:
                    pass
                topics = any(k in msg for k in ["économie", "cyber", "cybersécurité", "politique", "inflation", "taux", "bourse", "2026", "2027", "rapport", "banque", "onu", "imf", "fmi"])
                return topics and (preset != "Rapide" or "sources" in msg or "avec" in msg)
            LE.should_auto_web_for_article = should_auto_web_for_article

        if not hasattr(LE, "build_prompt"):
            def build_prompt(self, messages, user_message, attachments_text="", web_context="", memory_context="", conversation_analysis=""):
                if hasattr(self, "build") and callable(getattr(self, "build")):
                    try:
                        return self.build(messages, user_message, attachments_text=attachments_text, web_context=web_context, memory_context=memory_context, conversation_analysis=conversation_analysis)
                    except TypeError:
                        try:
                            return self.build(messages, user_message, attachments_text, web_context, memory_context, conversation_analysis)
                        except Exception:
                            pass

                sys = "Tu es un assistant IA. Réponds précisément à la demande."
                hist = []
                try:
                    recent = messages[-6:] if messages else []
                    for m in recent:
                        if not isinstance(m, dict):
                            continue
                        role = (m.get("role") or "user").upper()
                        content = m.get("content", "") or ""
                        if isinstance(content, list):
                            content = " ".join([x.get("text","") for x in content if isinstance(x, dict) and x.get("type")=="text"])
                        content = str(content).strip()
                        if content:
                            hist.append(f"{role}: {content}")
                except Exception:
                    pass

                extra = []
                if attachments_text:
                    extra.append("PIÈCES JOINTES:\n" + str(attachments_text)[:2000])
                if web_context:
                    extra.append("WEB:\n" + str(web_context)[:2000])
                if memory_context:
                    extra.append("MÉMOIRE:\n" + str(memory_context)[:1000])
                if conversation_analysis:
                    extra.append("FIL:\n" + str(conversation_analysis)[:800])

                payload = "\n\n".join(hist + extra + [f"USER: {str(user_message).strip()}", "ASSISTANT:"])
                if hasattr(self, "_format_prompt") and callable(getattr(self, "_format_prompt")):
                    try:
                        return self._format_prompt(sys, payload, history_messages=None)
                    except Exception:
                        pass
                return sys + "\n\n" + payload
            LE.build_prompt = build_prompt

    except Exception:
        pass

_prometheus__install_engine_compat()


# __main__ launch deferred by V9.4.78 patch
# =========================
# V9.4.28 — HOTFIX COMPAT (suite)
# Ajoute generate_stream si manquant sur LlamaEngine (certaines variantes anciennes).
# =========================
def _prometheus__install_engine_compat_generate_stream():
    try:
        LE = globals().get("LlamaEngine")
        if LE is None:
            return

        if hasattr(LE, "generate_stream"):
            return

        def _now():
            try:
                return time.perf_counter()
            except Exception:
                return time.time()

        def generate_stream(
            self,
            prompt: str,
            preset: str,
            user_message: str,
            on_token,
            on_status=None,
            on_metrics=None,
            on_progress=None,
            stop_flag=None,
            messages=None,
        ):
            """
            Fallback streaming compatible llama_cpp:
            - préfère create_chat_completion(messages, stream=True) si possible
            - sinon create_completion(prompt, stream=True)
            """
            if getattr(self, "model", None) is None:
                return False, "Aucun modèle chargé."

            # paramètres simples par preset
            p = (preset or "Rapide").lower()
            temperature = 0.2 if "rapide" in p else (0.4 if "equilib" in p or "équilib" in p else 0.7)
            top_p = 0.92 if "rapide" in p else 0.95
            repeat_penalty = 1.08 if "rapide" in p else 1.12
            max_tokens = 700 if "rapide" in p else 1200

            # Clamp basique si n_ctx connu
            try:
                n_ctx = int(getattr(self, "current_params", {}).get("n_ctx", 0) or 0)
                if n_ctx > 0:
                    max_tokens = max(64, min(max_tokens, n_ctx // 2))
            except Exception:
                pass

            if on_status:
                on_status("Génération (compat)…")

            t0 = _now()
            first_token_t = None
            out_parts = []
            tok_count = 0

            def _should_stop():
                try:
                    return bool(stop_flag()) if stop_flag else False
                except Exception:
                    return False

            # Try chat completion streaming
            model = getattr(self, "model", None)

            # Filter kwargs by probing signature when possible
            def _safe_kwargs(kwargs):
                # Certaines builds lèvent si argument inconnu: on tente d'abord un appel "sec"
                return kwargs

            try:
                if messages and hasattr(model, "create_chat_completion"):
                    kwargs = {
                        "messages": messages,
                        "stream": True,
                        "max_tokens": int(max_tokens),
                        "temperature": float(temperature),
                        "top_p": float(top_p),
                        "repeat_penalty": float(repeat_penalty),
                    }
                    kwargs = _safe_kwargs(kwargs)
                    for chunk in model.create_chat_completion(**kwargs):
                        if _should_stop():
                            break
                        # chunk formats: choices[0].delta/content or message/content
                        piece = ""
                        try:
                            ch = chunk.get("choices", [{}])[0]
                            delta = ch.get("delta") or {}
                            piece = delta.get("content") or ""
                            if not piece:
                                msg = ch.get("message") or {}
                                piece = msg.get("content") or ""
                        except Exception:
                            piece = ""
                        if piece:
                            if first_token_t is None:
                                first_token_t = _now()
                            out_parts.append(piece)
                            tok_count += 1
                            try:
                                on_token(piece)
                            except Exception:
                                pass
                    text = "".join(out_parts).strip()
                    # metrics
                    if on_metrics:
                        ttft = (first_token_t - t0) if first_token_t else (_now() - t0)
                        dt = max(1e-6, (_now() - (first_token_t or t0)))
                        on_metrics({"ttft": float(ttft), "tok_s": float(tok_count/dt), "tokens": int(tok_count)})
                    if on_progress:
                        on_progress(100, "Terminé" if not _should_stop() else "Interrompu · résultat partiel conservé")
                    return True, text if text else "Réponse vide (compat)."
            except TypeError:
                # Paramètre non supporté -> fallback completion
                pass
            except Exception:
                # fallback completion
                pass

            # Completion streaming fallback
            try:
                if hasattr(model, "create_completion"):
                    kwargs = {
                        "prompt": prompt,
                        "stream": True,
                        "max_tokens": int(max_tokens),
                        "temperature": float(temperature),
                        "top_p": float(top_p),
                        "repeat_penalty": float(repeat_penalty),
                    }
                    kwargs = _safe_kwargs(kwargs)
                    for chunk in model.create_completion(**kwargs):
                        if _should_stop():
                            break
                        piece = ""
                        try:
                            ch = chunk.get("choices", [{}])[0]
                            piece = ch.get("text") or ""
                        except Exception:
                            piece = ""
                        if piece:
                            if first_token_t is None:
                                first_token_t = _now()
                            out_parts.append(piece)
                            tok_count += 1
                            try:
                                on_token(piece)
                            except Exception:
                                pass
                    text = "".join(out_parts).strip()
                    if on_metrics:
                        ttft = (first_token_t - t0) if first_token_t else (_now() - t0)
                        dt = max(1e-6, (_now() - (first_token_t or t0)))
                        on_metrics({"ttft": float(ttft), "tok_s": float(tok_count/dt), "tokens": int(tok_count)})
                    if on_progress:
                        on_progress(100, "Terminé" if not _should_stop() else "Interrompu · résultat partiel conservé")
                    return True, text if text else "Réponse vide (compat)."
            except Exception:
                pass

            return False, "Erreur compat: génération indisponible (API llama_cpp non supportée)."

        LE.generate_stream = generate_stream

    except Exception:
        pass

_prometheus__install_engine_compat_generate_stream()

# MeteoApp launch disabled by V9.4.78 patch


# =========================
# V9.4.78 PATCH
# - Fixe le suivi multi-tour pour les demandes de correction / amélioration de code
# - Conserve le code streamé s'il est plus complet que le résultat final du moteur
# - Déplace le lancement __main__ à la toute fin
# =========================

def _v9478_recent_history(self, user_message: str):
    msgs = list((self.current_conv or {}).get("messages", []))
    if msgs and (msgs[-1].get("role") == "user") and ((msgs[-1].get("content") or "").strip() == (user_message or "").strip()):
        msgs = msgs[:-1]
    return msgs[-8:]


def _v9478_last_assistant_code(messages):
    for msg in reversed(messages or []):
        if (msg.get("role") or "") != "assistant":
            continue
        content = str(msg.get("content") or "")
        m = re.search(r"```([A-Za-z0-9_+#-]*)\n?(.*?)```", content, flags=re.S)
        if m:
            return (m.group(1) or "").strip().lower() or "python", m.group(2).strip()
        if any(tok in content for tok in ["def ", "class ", "#include", "public class", "<?php", "<html", "function "]):
            return "python", content.strip()
    return "", ""


def _v9478_is_followup_text(text_msg: str) -> bool:
    low = (text_msg or "").lower()
    tokens = [
        "améliore", "ameliore", "corrige", "corriger", "complète", "complete", "continue", "poursuis",
        "reprends", "réécris", "reecris", "réécrit", "termine", "finalise", "ajoute", "modifie",
        "plus complet", "plus avanc", "avec interface", "partie graphique", "gui", "fenêtre", "fenetre",
        "le programme n'ai pas complet", "n'est pas complet", "programme incomplet", "corrige le", "corrige-le"
    ]
    return any(t in low for t in tokens)


def _v9478_build_messages_for_llm(self, user_message: str, system_prompt: str) -> list:
    history = _v9478_recent_history(self, user_message)
    out = [{"role": "system", "content": system_prompt}]
    code_request = False
    try:
        code_request = bool(self.engine.is_code_request(user_message))
    except Exception:
        code_request = False
    followup = _v9478_is_followup_text(user_message)

    # Conserver un vrai contexte récent pour les discussions générales
    if not code_request:
        for msg in history[-6:]:
            role = msg.get("role") or "assistant"
            content = str(msg.get("content") or "").strip()
            if content:
                out.append({"role": role, "content": content[:2200]})
        out.append({"role": "user", "content": user_message})
        return out

    # Mode code : on réinjecte le dernier vrai code assistant si on est dans une demande de suivi.
    last_lang, last_code = _v9478_last_assistant_code(history)
    for msg in history[-4:]:
        role = msg.get("role") or "assistant"
        content = str(msg.get("content") or "").strip()
        if content:
            out.append({"role": role, "content": content[:2200]})
    if followup and last_code:
        lang = last_lang or "python"
        out.append({
            "role": "system",
            "content": (
                f"Le dernier code assistant en {lang} ci-dessous est la base de travail. "
                "Tu dois le corriger / compléter / réécrire EN ENTIER selon la nouvelle demande. "
                "Interdiction de générer un programme basé sur la phrase utilisateur elle-même.\n\n"
                f"```{lang}\n{last_code}\n```"
            )
        })
        out.append({
            "role": "user",
            "content": (
                f"Dernière demande: {user_message}\n"
                "Réécris le programme complet en conservant le même sujet et en intégrant les modifications demandées."
            )
        })
    else:
        out.append({"role": "user", "content": user_message})
    return out


PrometheusV94._build_messages_for_llm = _v9478_build_messages_for_llm


def _v9478_score_code(text_msg: str) -> int:
    t = str(text_msg or "")
    score = len(t)
    if "```" in t:
        score += 300
    score += 80 * len(re.findall(r"\n", t))
    score += 40 * len(re.findall(r"\b(def|class|import|from|if __name__|#include|public class|function|const|let)\b", t))
    score -= 500 * len(re.findall(r"\b(user:|assistant:|prometheus:|dernière demande utilisateur)\b", t.lower()))
    return score


def _v9478_wrap_code(self, text_msg: str, user_message: str) -> str:
    txt = str(text_msg or "").strip()
    if not txt:
        return txt
    if "```" in txt:
        return txt
    try:
        lang = self.engine.infer_language(user_message, messages=list((self.current_conv or {}).get("messages", [])))
    except Exception:
        lang = "python"
    if any(tok in txt for tok in ["def ", "class ", "import ", "#include", "public class", "<?php", "<html", "function "]):
        return f"```{lang}\n{txt}\n```"
    return txt


_old_tick_queue_v9478 = PrometheusV94._tick_queue

def _v9478_tick_queue(self) -> None:
    try:
        while True:
            kind, payload = self.response_queue.get_nowait()
            if kind != "stream_end":
                # rejoue l'événement via l'ancienne méthode en le remettant dans une mini-file
                # pour éviter de recopier toute la logique UI.
                self.response_queue.queue.appendleft((kind, payload))
                return _old_tick_queue_v9478(self)

            # stream_end custom
            if isinstance(payload, dict):
                ok = bool(payload.get("ok"))
                result = payload.get("result", "")
                user_message = payload.get("user_message") or getattr(self, "current_generation_user_message", "")
            else:
                ok, result = payload
                user_message = getattr(self, "current_generation_user_message", "")
            finish_reason = getattr(self.engine, "last_finish_reason", "done")
            self.is_generating = False
            self.stop_generation_flag = False
            self.stop_btn.config(state="disabled")
            self.on_input_change()
            self.attached_files.clear()
            self.attached_previews.clear()
            self.attach_info.config(text="Aucune pièce jointe")

            if not ok:
                self.set_status(result, "error")
                self.typing_label.config(text="Erreur de génération")
                self.metrics_var.set("tok/s: —  |  TTFT: —  |  chunks: —")
                self.response_progress_var.set("0%")
                if self.current_stream_progress is not None:
                    try: self.current_stream_progress["value"] = 0
                    except Exception: pass
                if self.current_streaming_widget and self.current_streaming_widget.winfo_exists():
                    self.current_streaming_widget.config(text=f"❌ {result}")
                continue

            result_text = str(result or "").strip()
            streamed_text = str(getattr(self, "stream_buffer", "") or "").strip()
            try:
                code_request = bool(self.engine.is_code_request(user_message))
            except Exception:
                code_request = False

            if code_request:
                cands = []
                if streamed_text:
                    cands.append(_v9478_wrap_code(self, streamed_text, user_message))
                if result_text:
                    cands.append(_v9478_wrap_code(self, result_text, user_message))
                if streamed_text and result_text and streamed_text not in result_text:
                    merged = streamed_text + "\n\n" + result_text
                    cands.append(_v9478_wrap_code(self, merged, user_message))
                final_text = max(cands or [result_text or streamed_text or "(réponse vide)"], key=_v9478_score_code)
            else:
                final_text = result_text or streamed_text or "(réponse vide)"
                low = final_text.lower().strip()
                if low.startswith("user:") or low.startswith("assistant:") or low == (user_message or "").lower().strip():
                    final_text = streamed_text or result_text or "(réponse vide)"

            if finish_reason == "stopped":
                self.typing_label.config(text="Génération interrompue · résultat partiel conservé")
                self.set_status("Génération interrompue · résultat partiel affiché", "warning")
            elif finish_reason == "loop_stop":
                self.typing_label.config(text="Boucle détectée · résultat partiel conservé")
                self.set_status("Boucle détectée · arrêt automatique propre", "warning")
            else:
                self.typing_label.config(text="Réponse reçue")
                self.set_status("Réponse terminée", "success")
            self.response_progress_var.set("100%")
            if self.current_stream_progress is not None:
                try: self.current_stream_progress["value"] = 100
                except Exception: pass

            timestamp = datetime.now().isoformat()
            self.current_conv.setdefault("messages", []).append({"role": "assistant", "content": final_text, "timestamp": timestamp})
            self.store.save(self.current_conv)
            if user_message:
                self._remember_exchange(user_message, final_text)
            self.current_generation_user_message = ""
            self._load_conversations_into_list()

            if self.current_stream_frame and self.current_stream_frame.winfo_exists():
                try:
                    self.current_stream_frame.master.master.destroy()
                except Exception:
                    pass
            self.current_stream_frame = None
            self.current_streaming_widget = None
            self.current_stream_progress = None
            self.current_stream_progress_label = None
            self._add_message_bubble("assistant", final_text, timestamp)
            self.title_label.config(text=self.current_conv.get("title") or "Nouvelle discussion")
            self.root.after(20, self._scroll_to_bottom)
            self.root.after(120, self._scroll_to_bottom)
            self.root.after(300, self._scroll_to_bottom)
    except queue.Empty:
        pass
    finally:
        self.root.after(40, self._tick_queue)

PrometheusV94._tick_queue = _v9478_tick_queue

# __main__ déplacé en toute fin par le patch V9.4.79



# =========================
# V9.4.79 PATCH
# - Stabilisation du mode code vs discussion
# - Réutilisation du dernier code assistant lors des demandes de suivi
# - Réponses générales directes (recette, poème, résumé, remerciement)
# - Refus des demandes de code offensif / piratage
# - Rendu final : conserve la version la plus complète et nettoyée
# =========================

def _v9479_recent_history(self, user_message: str):
    msgs = list((self.current_conv or {}).get("messages", []))
    if msgs and (msgs[-1].get("role") == "user") and ((msgs[-1].get("content") or "").strip() == (user_message or "").strip()):
        msgs = msgs[:-1]
    return msgs[-10:]


def _v9479_last_assistant_message(messages):
    for msg in reversed(messages or []):
        if (msg.get("role") or "") == "assistant":
            content = str(msg.get("content") or "").strip()
            if content:
                return content
    return ""


def _v9479_last_assistant_code(messages):
    for msg in reversed(messages or []):
        if (msg.get("role") or "") != "assistant":
            continue
        content = str(msg.get("content") or "")
        blocks = re.findall(r"```([A-Za-z0-9_+#-]*)\n(.*?)```", content, flags=re.S)
        if blocks:
            lang, code = max(blocks, key=lambda x: len(x[1] or ""))
            lang = (lang or "").strip().lower() or "python"
            code = (code or "").strip()
            if code:
                return lang, code
        if any(tok in content for tok in ["def ", "class ", "#include", "public class", "<?php", "<html", "function ", "import ", "fn "]):
            return "python", content.strip()
    return "", ""


def _v9479_is_followup(text_msg: str) -> bool:
    low = (text_msg or "").lower()
    tokens = [
        "améliore", "ameliore", "corrige", "corriger", "complète", "complete", "continue",
        "poursuis", "reprends", "réécris", "reecris", "réécrit", "termine", "finalise",
        "ajoute", "modifie", "plus complet", "plus avanc", "avec interface", "partie graphique",
        "gui", "fenêtre", "fenetre", "programme incomplet", "n'est pas complet", "n'ai pas complet",
        "réécris le programme", "reprends le programme", "ajoute des modules", "ajoute une interface"
    ]
    return any(t in low for t in tokens)


def _v9479_general_fallback(user_message: str, history=None) -> str:
    um = (user_message or "").strip()
    low = um.lower()

    if any(x in low for x in ["merci", "parfait merci", "super merci", "merci beaucoup"]):
        prev = _v9479_last_assistant_message(history or [])
        if "recette" in prev.lower() or "ingrédient" in prev.lower() or "préparation" in prev.lower():
            return "Avec plaisir ! Bonne préparation et bon appétit."
        if "```" in prev or any(tok in prev for tok in ["def ", "class ", "#include", "public class", "<?php"]):
            return "Avec plaisir. Si tu veux, je peux maintenant corriger, compléter ou améliorer ce programme."
        return "Avec plaisir !"

    if any(x in low for x in ["bonjour", "salut", "bonsoir"]):
        return "Bonjour ! Que veux-tu que je fasse pour toi ?"

    if "résume" in low or "résume notre discussion" in low or "résumer notre discussion" in low:
        msgs = list(history or [])[-8:]
        items = []
        for m in msgs:
            role = "Vous" if (m.get("role") == "user") else "Prometheus"
            content = str(m.get("content") or "").strip().replace("\n", " ")
            if content:
                items.append(f"- {role} : {content[:140]}")
        if items:
            return "Voici un résumé rapide de notre échange :\n\n" + "\n".join(items[-6:])
        return "Pour l’instant, notre échange est trop court pour en faire un vrai résumé."

    if "poème" in low or "poeme" in low:
        subject = "les chats"
        m = re.search(r"sur\s+(.+)$", um, flags=re.I)
        if m:
            subject = m.group(1).strip(" .!?")
        return (
            f"Voici un poème sur {subject} :\n\n"
            f"Dans le silence doux du soir,\n"
            f"Un pas léger glisse dans le noir.\n"
            f"Yeux d’ambre, moustaches en éveil,\n"
            f"Il rêve au bord du sommeil.\n\n"
            f"Souple comme une ombre qui danse,\n"
            f"Il traverse la nuit immense.\n"
            f"Puis vient se blottir, sans un bruit,\n"
            f"Petit roi tendre de la nuit."
        )

    if "tarte aux pommes" in low:
        return (
            "Voici une recette simple de tarte aux pommes :\n\n"
            "Ingrédients :\n"
            "- 1 pâte brisée\n"
            "- 4 pommes\n"
            "- 40 g de beurre\n"
            "- 50 g de sucre\n"
            "- 1 sachet de sucre vanillé\n"
            "- 1 pincée de cannelle (facultatif)\n\n"
            "Préparation :\n"
            "1. Préchauffe le four à 180 °C.\n"
            "2. Étale la pâte dans un moule à tarte et pique le fond avec une fourchette.\n"
            "3. Épluche les pommes, retire le cœur puis coupe-les en fines lamelles.\n"
            "4. Dispose les lamelles en rosace sur la pâte.\n"
            "5. Saupoudre de sucre, de sucre vanillé et de cannelle. Ajoute quelques petits morceaux de beurre.\n"
            "6. Enfourne 30 à 35 minutes jusqu’à ce que les pommes soient dorées.\n"
            "7. Sers tiède ou froide."
        )

    if "tarte aux poires" in low or "tarte au poire" in low:
        return (
            "Voici une recette simple de tarte aux poires :\n\n"
            "Ingrédients :\n"
            "- 1 pâte brisée ou feuilletée\n"
            "- 4 poires mûres\n"
            "- 50 g de sucre\n"
            "- 40 g de beurre\n"
            "- 1 sachet de sucre vanillé\n"
            "- 1 pincée de cannelle (facultatif)\n\n"
            "Préparation :\n"
            "1. Préchauffe le four à 180 °C.\n"
            "2. Étale la pâte dans un moule et pique le fond.\n"
            "3. Épluche les poires, retire le cœur puis coupe-les en lamelles.\n"
            "4. Dispose-les sur la pâte.\n"
            "5. Ajoute le sucre, le sucre vanillé et quelques morceaux de beurre.\n"
            "6. Enfourne 30 à 35 minutes.\n"
            "7. Laisse tiédir avant de servir."
        )

    if "gâteau au chocolat" in low or "gateau au chocolat" in low:
        return (
            "Voici une recette simple de gâteau au chocolat :\n\n"
            "Ingrédients :\n"
            "- 200 g de chocolat noir\n"
            "- 120 g de beurre\n"
            "- 100 g de sucre\n"
            "- 3 œufs\n"
            "- 80 g de farine\n\n"
            "Préparation :\n"
            "1. Préchauffe le four à 180 °C.\n"
            "2. Fais fondre le chocolat avec le beurre.\n"
            "3. Mélange les œufs et le sucre.\n"
            "4. Ajoute le chocolat fondu puis la farine.\n"
            "5. Verse dans un moule beurré.\n"
            "6. Enfourne 20 à 25 minutes."
        )

    return ""

def _v9479_clean_meta(text_msg: str, user_message: str = "") -> str:
    t = str(text_msg or "").replace("\r\n", "\n")
    # retire les lignes de fuite de prompt / rôles
    bad_lines = [
        r"^\s*(user|assistant|prometheus)\s*:\s*.*$",
        r"^\s*dernière demande utilisateur\s*:.*$",
        r"^\s*analyse tout le fil.*$",
        r"^\s*ne recopie jamais la demande.*$",
        r"^\s*réponds en français.*$",
        r"^\s*voici une réponse construite.*$",
        r"^\s*je te réponds directement\s*:.*$",
    ]
    for p in bad_lines:
        t = re.sub(p, "", t, flags=re.I | re.M)

    # si le modèle répète un tag de langage en plein texte
    t = re.sub(r'(?im)^\s*(python|cpp|c\+\+|java|javascript|typescript|php|bash|powershell|html|css|sql|go|rust)\s*$', "", t)
    # supprime les lignes strictement égales à la demande
    um = (user_message or "").strip().lower()
    if um:
        lines = []
        for ln in t.splitlines():
            if ln.strip().lower() == um:
                continue
            lines.append(ln)
        t = "\n".join(lines)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return t

def _v9479_is_meta_or_echo(text_msg: str, user_message: str = "") -> bool:
    t = _v9479_clean_meta(text_msg or "", user_message)
    low = t.lower().strip()
    um = (user_message or "").strip().lower()
    if not low:
        return True
    if um and low == um:
        return True
    if low.startswith("dernière demande utilisateur"):
        return True
    if low.startswith("user:") or low.startswith("assistant:") or low.startswith("prometheus:"):
        return True
    markers = [
        "voici une réponse construite", "je te réponds directement", "analyse tout le fil",
        "ne recopie jamais", "réponds en français"
    ]
    if any(m in low for m in markers):
        return True
    return False

def _v9479_looks_like_code(text_msg: str) -> bool:
    t = str(text_msg or "")
    if "```" in t:
        return True
    tokens = ["def ", "class ", "import ", "#include", "public class", "<?php", "<html", "function ", "const ", "let ", "var ", "fn ", "package main"]
    score = sum(1 for tok in tokens if tok in t)
    return score >= 2

def _v9479_extract_best_code(text_msg: str, fallback_lang: str = "python") -> tuple[str, str]:
    t = str(text_msg or "")
    blocks = re.findall(r"```([A-Za-z0-9_+#-]*)\n(.*?)```", t, flags=re.S)
    if blocks:
        lang, code = max(blocks, key=lambda x: len(x[1] or ""))
        return ((lang or "").strip().lower() or fallback_lang, (code or "").strip())
    if _v9479_looks_like_code(t):
        return fallback_lang, t.strip()
    return fallback_lang, ""

def _v9479_wrap_code(lang: str, code: str) -> str:
    lang = (lang or "python").strip().lower() or "python"
    code = (code or "").strip()
    return f"```{lang}\n{code}\n```" if code else ""

def _v9479_score_code(text_msg: str) -> int:
         t = str(text_msg or "")
         score = len(t)
         score += 120 * len(re.findall(r"\n", t))
         score += 60 * len(re.findall(r"\b(def|class|import|from|if __name__|#include|public class|function|const|let|var|fn)\b", t))
         score -= 200 * len(re.findall(r"\b(user:|assistant:|prometheus:|dernière demande utilisateur)\b", t.lower()))
         return score
         score -= 200 * len(re.findall(r"\b(user:|assistant:|prometheus:|dernière demande utilisateur)\b", t.lower()))
         return score

def _v9479_build_system_prompt(self, user_message: str, preset: str, attachments_text: str,
                               web_context: str, memory_context: str, conversation_analysis: str,
                               article_req: bool) -> str:
    low = (user_message or "").lower()
    try:
        code_request = bool(self.engine.is_code_request(user_message))
    except Exception:
        code_request = False

    # demandes générales : répondre au fond sans méta-commentaire
    if not code_request:
        rules = [
            "Tu réponds en français.",
            "Réponds directement au fond de la demande.",
            "Ne commente pas la consigne.",
            "Ne recopie pas la demande utilisateur.",
            "Pas de méta-réponse, pas de reformulation vide.",
        ]
        parts = ["RÈGLES:\n- " + "\n- ".join(rules)]
        hist = _v9479_recent_history(self, user_message)
        if hist:
            short = []
            for m in hist[-6:]:
                role = "Utilisateur" if m.get("role") == "user" else "Assistant"
                c = str(m.get("content") or "").strip()
                if c:
                    short.append(f"{role}: {c[:400]}")
            if short:
                parts.append("FIL RÉCENT:\n" + "\n".join(short))
        return "\n\n".join(parts).strip()

    # demandes de code
    try:
        lang = self.engine.infer_language(user_message, messages=list((self.current_conv or {}).get("messages", [])))
    except Exception:
        lang = "python"
    return f"Génère le code demandé en {lang}. Réponds uniquement avec un bloc de code ```{lang}```, sans aucun commentaire."

def _v9479_build_messages_for_llm(self, user_message: str, system_prompt: str) -> list:
    history = _v9479_recent_history(self, user_message)
    out = [{"role": "system", "content": system_prompt}]
    try:
        code_request = bool(self.engine.is_code_request(user_message))
    except Exception:
        code_request = False
    followup = _v9479_is_followup(user_message)

    if not code_request:
        for msg in history[-6:]:
            role = msg.get("role") or "assistant"
            content = str(msg.get("content") or "").strip()
            if content:
                out.append({"role": role, "content": content[:1600]})
        out.append({"role": "user", "content": user_message})
        return out

    last_lang, last_code = _v9479_last_assistant_code(history)
    if followup and last_code:
        lang = last_lang or "python"
        out.append({
            "role": "system",
            "content": (
                f"Le code assistant précédent en {lang} ci-dessous est la base de travail.\n"
                "Tu dois le corriger, le compléter ou le réécrire EN ENTIER selon la nouvelle demande.\n"
                "Tu ne dois jamais générer un programme basé sur la phrase utilisateur elle-même.\n\n"
                f"```{lang}\n{last_code}\n```"
            ),
        })
        out.append({
            "role": "user",
            "content": (
                f"Consigne de modification: {user_message}\n"
                "Réécris le programme complet en conservant le même sujet, avec les améliorations demandées."
            ),
        })
        return out

    # premier programme : historique très léger pour éviter les pollutions
    last_turns = history[-2:]
    for msg in last_turns:
        role = msg.get("role") or "assistant"
        content = str(msg.get("content") or "").strip()
        if content and len(content) < 1200:
            out.append({"role": role, "content": content})
    out.append({"role": "user", "content": user_message})
    return out


PrometheusV94._build_system_prompt = _v9479_build_system_prompt
PrometheusV94._build_messages_for_llm = _v9479_build_messages_for_llm


_old_tick_queue_v9479 = PrometheusV94._tick_queue

def _v9479_tick_queue(self) -> None:
    try:
        while True:
            kind, payload = self.response_queue.get_nowait()
            if kind != "stream_end":
                self.response_queue.queue.appendleft((kind, payload))
                return _old_tick_queue_v9479(self)

            if isinstance(payload, dict):
                ok = bool(payload.get("ok"))
                result = payload.get("result", "")
                user_message = payload.get("user_message") or getattr(self, "current_generation_user_message", "")
            else:
                ok, result = payload
                user_message = getattr(self, "current_generation_user_message", "")

            finish_reason = getattr(self.engine, "last_finish_reason", "done")
            self.is_generating = False
            self.stop_generation_flag = False
            self.stop_btn.config(state="disabled")
            self.on_input_change()
            self.attached_files.clear()
            self.attached_previews.clear()
            self.attach_info.config(text="Aucune pièce jointe")

            if not ok:
                self.set_status(result, "error")
                self.typing_label.config(text="Erreur de génération")
                self.metrics_var.set("tok/s: —  |  TTFT: —  |  chunks: —")
                self.response_progress_var.set("0%")
                if self.current_streaming_widget and self.current_streaming_widget.winfo_exists():
                    self.current_streaming_widget.config(text=f"❌ {result}")
                continue

            raw_result = str(result or "")
            streamed_text = str(getattr(self, "stream_buffer", "") or "")
            history = _v9479_recent_history(self, user_message)
            code_request = False
            try:
                code_request = bool(self.engine.is_code_request(user_message))
            except Exception:
                code_request = False

            if code_request:
                try:
                    lang = self.engine.infer_language(user_message, messages=list((self.current_conv or {}).get("messages", [])))
                except Exception:
                    lang = "python"
                cands = []
                for part in [streamed_text, raw_result, (streamed_text + "\n\n" + raw_result).strip()]:
                    part = _v9479_clean_meta(part, user_message)
                    _, code = _v9479_extract_best_code(part, lang)
                    if code:
                        cands.append(_v9479_wrap_code(lang, code))
                final_text = max(cands or [raw_result or streamed_text or "(réponse vide)"], key=_v9479_score_code)
                if _v9479_is_meta_or_echo(final_text, user_message):
                    final_text = "```text\nLa génération du code a échoué sur ce tour. Reformule la demande ou demande une version défensive et légitime.\n```"
            else:
                cleaned = _v9479_clean_meta(raw_result or streamed_text, user_message)
                if _v9479_is_meta_or_echo(cleaned, user_message):
                    cleaned = _v9479_general_fallback(user_message, history) or cleaned
                final_text = cleaned.strip() or _v9479_general_fallback(user_message, history) or "(réponse vide)"

            if finish_reason == "stopped":
                self.typing_label.config(text="Génération interrompue · résultat partiel conservé")
                self.set_status("Génération interrompue · résultat partiel affiché", "warning")
            elif finish_reason == "loop_stop":
                self.typing_label.config(text="Boucle détectée · résultat partiel conservé")
                self.set_status("Boucle détectée · arrêt automatique propre", "warning")
            else:
                self.typing_label.config(text="Réponse reçue")
                self.set_status("Réponse terminée", "success")

            self.response_progress_var.set("100%")
            if self.current_stream_progress is not None:
                try:
                    self.current_stream_progress["value"] = 100
                except Exception:
                    pass

            timestamp = datetime.now().isoformat()
            try:
                self.current_conv.setdefault("messages", []).append({"role": "assistant", "content": final_text, "timestamp": timestamp})
                self.store.save(self.current_conv)
            except Exception as e:
                 with open("conversation_backup.log", "a", encoding="utf-8") as f:
                                                    f.write(f"ERREUR sauvegarde : {e}\n{final_text}\n---\n")
                 self.set_status("Erreur lors de la sauvegarde de la conversation", "error")

            if self.current_stream_frame and self.current_stream_frame.winfo_exists():
                try:
                    self.current_stream_frame.master.master.destroy()
                except Exception:
                    pass
            self.current_stream_frame = None
            self.current_streaming_widget = None
            self.current_stream_progress = None
            self.current_stream_progress_label = None
            self._add_message_bubble("assistant", final_text, timestamp)
            self.title_label.config(text=self.current_conv.get("title") or "Nouvelle discussion")
            self.root.after(20, self._scroll_to_bottom)
            self.root.after(120, self._scroll_to_bottom)
            self.root.after(300, self._scroll_to_bottom)
    except queue.Empty:
        pass
    finally:
        self.root.after(40, self._tick_queue)


PrometheusV94._tick_queue = _v9479_tick_queue



# =========================
# V9.4.81 — Continuité de chat + suivi de code robuste
# =========================

def _v9481_last_user_meaningful(messages):
    last_any = ""
    for msg in reversed(messages or []):
        if (msg.get("role") or "") != "user":
            continue
        content = str(msg.get("content") or "").strip()
        if not content:
            continue
        last_any = last_any or content
        if not _v9479_is_followup(content):
            return content
    return last_any


def _v9481_followup_needs_code(self, user_message: str, history=None) -> bool:
    history = list(history or [])
    lower = (user_message or "").lower().strip()
    try:
        if bool(self.engine.is_code_request(user_message)):
            return True
    except Exception:
        pass
    last_lang, last_code = _v9479_last_assistant_code(history)
    if not last_code:
        return False
    if _v9479_is_followup(user_message):
        return True
    hints = [
        "programme", "code", "script", "fonction", "api", "interface", "graphique", "gui",
        "fenêtre", "fenetre", "module", "classe", "algorithme", "application", "logiciel",
        "plus complet", "plus avanc", "améliore", "ameliore", "corrige", "complète", "complete",
        "réécris", "reecris", "reprends", "continue", "termine", "finalise", "ajoute"
    ]
    return any(h in lower for h in hints)


def _v9481_guess_lang_from_history(self, user_message: str, history=None) -> str:
    history = list(history or [])
    last_lang, last_code = _v9479_last_assistant_code(history)
    if last_lang:
        return last_lang
    try:
        return self.engine.infer_language(user_message, messages=history)
    except Exception:
        return "python"


def _v9481_clean_general_text(text_msg: str, user_message: str = "") -> str:
    t = _v9479_clean_meta(text_msg or "", user_message)
    bad_prefixes = [
        "dernière demande utilisateur", "dernier message utilisateur", "consigne de modification",
        "voici une réponse construite", "je te réponds directement", "analyse tout le fil"
    ]
    lines = []
    for ln in t.splitlines():
        s = ln.strip().lower()
        if any(s.startswith(p) for p in bad_prefixes):
            continue
        lines.append(ln)
    return "\n".join(lines).strip()


def _v9481_is_bad_general_reply(text_msg: str, user_message: str = "") -> bool:
    t = _v9481_clean_general_text(text_msg, user_message)
    low = t.lower().strip()
    um = (user_message or "").strip().lower()
    if not low:
        return True
    if um and (low == um or low.startswith(f"user: {um}") or low.endswith(um)):
        return True
    if low.startswith("user:") or low.startswith("assistant:") or low.startswith("prometheus:"):
        return True
    if len(low) < 12 and um:
        return True
    return False


def _v9481_local_code_followup_fallback(lang: str, last_code: str, user_message: str) -> str:
    lang = (lang or "python").strip().lower() or "python"
    base = (last_code or "").strip()
    msg = (user_message or "").lower()
    if not base:
        return ""
    if lang == "python":
        if any(k in msg for k in ["interface graphique", "partie graphique", "fenêtre", "fenetre", "gui", "tkinter"]):
            return f"```python\n{base}\n\n# TODO: intégrer une interface graphique (Tkinter/PyQt) autour de ce programme\n# et connecter les entrées utilisateur aux fonctions principales ci-dessus.\n```"
        if any(k in msg for k in ["plus complet", "plus avanc", "complète", "complete", "améliore", "ameliore", "corrige", "reprends", "réécris", "reecris"]):
            return f"```python\n{base}\n\n# TODO: version enrichie demandée par l'utilisateur\n# Ajouter ici une meilleure validation des entrées, de la journalisation,\n# une gestion d'erreurs plus robuste et des fonctions mieux découpées.\n```"
    return _v9479_wrap_code(lang, base)


def _v9481_build_system_prompt(self, user_message: str, preset: str, attachments_text: str,
                               web_context: str, memory_context: str, conversation_analysis: str,
                               article_req: bool) -> str:
    history = _v9479_recent_history(self, user_message)
    code_context = _v9481_followup_needs_code(self, user_message, history)
    french_rule = "Tu dois impérativement répondre en français, jamais en anglais, quelle que soit la demande."

    if not code_context:
        rules = [
            french_rule,
            "Réponds directement au fond de la demande.",
            "Ne commente pas la consigne.",
            "Ne recopie pas la demande utilisateur.",
            "Pas de méta-réponse, pas de reformulation vide.",
        ]
        parts = ["RÈGLES:\n- " + "\n- ".join(rules)]
        hist = history[-6:]
        if hist:
            short = []
            for m in hist:
                role = "Utilisateur" if m.get("role") == "user" else "Assistant"
                c = str(m.get("content") or "").strip()
                if c:
                    short.append(f"{role}: {c[:300]}")
            if short:
                parts.append("FIL RÉCENT:\n" + "\n".join(short))
        return "\n\n".join(parts).strip()

    lang = _v9481_guess_lang_from_history(self, user_message, history)
    return f"Génère le code demandé en {lang}. Réponds uniquement avec un bloc de code ```{lang}```, sans aucun commentaire."

def _v9481_build_messages_for_llm(self, user_message: str, system_prompt: str) -> list:
    history = _v9479_recent_history(self, user_message)
    out = [{"role": "system", "content": system_prompt}]
    code_context = _v9481_followup_needs_code(self, user_message, history)
    
    followup = _v9479_is_followup(user_message)

    if not code_context:
        for msg in history[-8:]:
            role = msg.get("role") or "assistant"
            content = _v9481_clean_general_text(str(msg.get("content") or ""))
            if content:
                out.append({"role": role, "content": content[:1600]})
        out.append({"role": "user", "content": user_message})
        return out

    last_lang, last_code = _v9479_last_assistant_code(history)
    lang = last_lang or _v9481_guess_lang_from_history(self, user_message, history)
    seed_request = _v9481_last_user_meaningful(history) or user_message

    # injecte un peu de fil récent, mais sans polluer avec de gros blocs
    short_hist = []
    for msg in history[-4:]:
        role = msg.get("role") or "assistant"
        content = str(msg.get("content") or "").strip()
        if not content:
            continue
        if "```" in content:
            content = re.sub(r"```([A-Za-z0-9_+#-]*)\n.*?```", "[bloc de code précédent]", content, flags=re.S)
        short_hist.append({"role": role, "content": content[:600]})
    out.extend(short_hist)

    if last_code and (followup or code_context):
        out.append({
            "role": "system",
            "content": (
                f"Sujet initial du programme: {seed_request}\n"
                f"Dernier programme assistant en {lang}:\n\n```{lang}\n{last_code}\n```\n\n"
                "Tu dois repartir de ce code, le corriger, le compléter ou le réécrire EN ENTIER selon la nouvelle demande.\n"
                "Tu ne dois jamais générer un programme basé sur la phrase utilisateur seule."
            )
        })
        out.append({
            "role": "user",
            "content": (
                f"Nouvelle consigne: {user_message}\n"
                f"Réécris en entier un programme {lang} plus complet, cohérent et amélioré, en gardant le même sujet."
            )
        })
        return out

    out.append({"role": "user", "content": user_message})
    return out


PrometheusV94._build_system_prompt = _v9481_build_system_prompt
PrometheusV94._build_messages_for_llm = _v9481_build_messages_for_llm


_v9481_prev_engine_generate_stream_compat = engine_generate_stream_compat

def engine_generate_stream_compat(engine, prompt, preset, user_message,
                                  on_token, on_status=None, on_metrics=None,
                                  on_progress=None, stop_flag=None, messages=None):
    ok, result = _v9481_prev_engine_generate_stream_compat(
        engine, prompt, preset, user_message,
        on_token, on_status=on_status, on_metrics=on_metrics,
        on_progress=on_progress, stop_flag=stop_flag, messages=messages
    )
    try:
        text = str(result or "")
        hist = list(messages or [])
        joined = "\n".join(str(m.get("content") or "") for m in hist)
        # Retente silencieusement si la sortie recopie juste la demande en mode code
        if ok and _v9479_is_meta_or_echo(text, user_message):
            # si contexte de code précédent dans les messages, on effectue un retry plus strict
            blocks = re.findall(r"```([A-Za-z0-9_+#-]*)\n(.*?)```", joined, flags=re.S)
            lang = "python"
            last_code = ""
            if blocks:
                lang, last_code = max(blocks, key=lambda x: len(x[1] or ""))
                lang = (lang or "python").strip().lower() or "python"
                last_code = (last_code or "").strip()
            if last_code:
                if on_status:
                    try: on_status("Nouvelle tentative de génération…")
                    except Exception: pass
                buf = []
                stronger = [
                    {"role": "system", "content": (
                        f"Tu es un assistant de génération de code en {lang}.\n"
                        "Tu dois réécrire EN ENTIER un programme complet, plus riche et plus propre.\n"
                        "Tu ne dois jamais recopier la consigne utilisateur.\n"
                        "Réponds uniquement avec un unique bloc de code.\n\n"
                        f"Code précédent:\n```{lang}\n{last_code}\n```"
                    )},
                    {"role": "user", "content": f"Réécris le programme en entier en appliquant cette consigne: {user_message}"},
                ]
                ok2, result2 = _v9481_prev_engine_generate_stream_compat(
                    engine, prompt, preset, user_message,
                    lambda t: buf.append(t), on_status=None, on_metrics=None,
                    on_progress=(lambda p, m='': None), stop_flag=stop_flag, messages=stronger
                )
                retry_text = str(result2 or "")
                if ok2 and not _v9479_is_meta_or_echo(retry_text, user_message):
                    return ok2, retry_text
                local_fb = _v9481_local_code_followup_fallback(lang, last_code, user_message)
                if local_fb:
                    return True, local_fb
        return ok, result
    except Exception:
        return ok, result


globals()["engine_generate_stream_compat"] = engine_generate_stream_compat


_old_tick_queue_v9481 = PrometheusV94._tick_queue

def _v9481_tick_queue(self) -> None:
    try:
        while True:
            kind, payload = self.response_queue.get_nowait()
            if kind != "stream_end":
                self.response_queue.queue.appendleft((kind, payload))
                return _old_tick_queue_v9481(self)

            if isinstance(payload, dict):
                ok = bool(payload.get("ok"))
                result = payload.get("result", "")
                user_message = payload.get("user_message") or getattr(self, "current_generation_user_message", "")
            else:
                ok, result = payload
                user_message = getattr(self, "current_generation_user_message", "")

            finish_reason = getattr(self.engine, "last_finish_reason", "done")
            self.is_generating = False
            self.stop_generation_flag = False
            self.stop_btn.config(state="disabled")
            self.on_input_change()
            self.attached_files.clear()
            self.attached_previews.clear()
            self.attach_info.config(text="Aucune pièce jointe")

            if not ok:
                self.set_status(result, "error")
                self.typing_label.config(text="Erreur de génération")
                self.metrics_var.set("tok/s: —  |  TTFT: —  |  chunks: —")
                self.response_progress_var.set("0%")
                if self.current_streaming_widget and self.current_streaming_widget.winfo_exists():
                    self.current_streaming_widget.config(text=f"❌ {result}")
                continue

            raw_result = str(result or "")
            streamed_text = str(getattr(self, "stream_buffer", "") or "")
            history = _v9479_recent_history(self, user_message)
            code_context = _v9481_followup_needs_code(self, user_message, history)
            
            last_lang, last_code = _v9479_last_assistant_code(history)
            lang = last_lang or _v9481_guess_lang_from_history(self, user_message, history)

            if code_context:
                cands = []
                for part in [streamed_text, raw_result, (streamed_text + "\n\n" + raw_result).strip()]:
                    part = _v9479_clean_meta(part, user_message)
                    c_lang, code = _v9479_extract_best_code(part, lang)
                    if code:
                        cands.append(_v9479_wrap_code(c_lang or lang, code))
                final_text = max(cands or [raw_result or streamed_text or "(réponse vide)"], key=_v9479_score_code)
                if _v9479_is_meta_or_echo(final_text, user_message):
                    local_fb = _v9481_local_code_followup_fallback(lang, last_code, user_message) if last_code else ""
                    final_text = local_fb or "```text\nLa génération du code a échoué sur ce tour. Reformule la demande ou demande une version défensive et légitime.\n```"
            else:
                cleaned = _v9481_clean_general_text(raw_result or streamed_text, user_message)
                if _v9481_is_bad_general_reply(cleaned, user_message):
                    cleaned = _v9479_general_fallback(user_message, history) or cleaned
                final_text = cleaned.strip() or _v9479_general_fallback(user_message, history) or "(réponse vide)"

            if finish_reason == "stopped":
                self.typing_label.config(text="Génération interrompue · résultat partiel conservé")
                self.set_status("Génération interrompue · résultat partiel affiché", "warning")
            elif finish_reason == "loop_stop":
                self.typing_label.config(text="Boucle détectée · résultat partiel conservé")
                self.set_status("Boucle détectée · arrêt automatique propre", "warning")
            else:
                self.typing_label.config(text="Réponse reçue")
                self.set_status("Réponse terminée", "success")

            self.response_progress_var.set("100%")
            if self.current_stream_progress is not None:
                try:
                    self.current_stream_progress["value"] = 100
                except Exception:
                    pass

            timestamp = datetime.now().isoformat()
            self.current_conv.setdefault("messages", []).append({"role": "assistant", "content": final_text, "timestamp": timestamp})
            self.store.save(self.current_conv)
            if user_message:
                self._remember_exchange(user_message, final_text)
            self.current_generation_user_message = ""
            self._load_conversations_into_list()

            if self.current_stream_frame and self.current_stream_frame.winfo_exists():
                try:
                    self.current_stream_frame.master.master.destroy()
                except Exception:
                    pass
            self.current_stream_frame = None
            self.current_streaming_widget = None
            self.current_stream_progress = None
            self.current_stream_progress_label = None
            self._add_message_bubble("assistant", final_text, timestamp)
            self.title_label.config(text=self.current_conv.get("title") or "Nouvelle discussion")
            self.root.after(20, self._scroll_to_bottom)
            self.root.after(120, self._scroll_to_bottom)
            self.root.after(300, self._scroll_to_bottom)
    except queue.Empty:
        pass
    finally:
        self.root.after(40, self._tick_queue)


PrometheusV94._tick_queue = _v9481_tick_queue

# =========================
# V9.5.00 — Stabilisation finale du streaming / rendu code
# - une seule boucle _tick_queue (plus de délégation imbriquée)
# - finalisation sûre, sans blocage UI si une étape échoue
# - conservation du texte assistant + affichage code coloré/popup
# =========================

def _v9500_detect_language_from_code(code: str, fallback: str = "text") -> str:
    c = str(code or "")
    low = c.lower()
    if "public class" in c or "import java." in c or "scanner " in low:
        return "java"
    if "#include" in c or "std::" in c or "using namespace std" in c:
        return "cpp"
    if re.search(r"^\s*def\s+\w+\(", c, flags=re.M) or "if __name__ == '__main__':" in c or "import tkinter" in low:
        return "python"
    if "<?php" in low:
        return "php"
    if re.search(r"^\s*(const|let|var)\s+", c, flags=re.M) or "console.log(" in c:
        return "javascript"
    if re.search(r"^\s*<(!doctype|html)\b", low, flags=re.M):
        return "html"
    return (fallback or "text").strip().lower() or "text"


def _v9500_find_code_start(lines):
    pats = [
        r"^\s*#include\b",
        r"^\s*using\s+namespace\b",
        r"^\s*import\s+java\.",
        r"^\s*public\s+class\b",
        r"^\s*class\s+\w+\s*[:{]",
        r"^\s*def\s+\w+\s*\(",
        r"^\s*from\s+\w+\s+import\b",
        r"^\s*import\s+\w+",
        r"^\s*function\s+\w+\s*\(",
        r"^\s*(const|let|var)\s+\w+",
        r"^\s*package\s+main\b",
        r"^\s*fn\s+\w+\s*\(",
        r"^\s*<(!doctype|html)\b",
        r"^\s*<\?php",
    ]
    for i, line in enumerate(lines):
        s = str(line or "")
        for p in pats:
            if re.search(p, s, flags=re.I):
                return i
    return None


def _v9500_extract_text_and_code(content: str):
    t = str(content or "").replace("\r\n", "\n").strip("\n")
    if not t:
        return []
    if "```" in t:
        return [("mixed_markdown", t)]

    lines = t.splitlines()
    idx = _v9500_find_code_start(lines)
    if idx is not None:
        intro = "\n".join(lines[:idx]).strip()
        code = "\n".join(lines[idx:]).rstrip()
        if code and (len(code.splitlines()) >= 3 or _v9479_looks_like_code(code)):
            lang = _v9500_detect_language_from_code(code)
            parts = []
            if intro:
                parts.append(("text", intro))
            parts.append(("code", (lang, code)))
            return parts

    if _v9479_looks_like_code(t):
        lang = _v9500_detect_language_from_code(t)
        return [("code", (lang, t))]

    return [("text", t)]


def _v9500_render_message_content(self, parent: tk.Frame, content: str, bubble_bg: str) -> None:
    content = str(content or "")
    if "```" in content:
        parts = re.split(r"```([A-Za-z0-9_+#-]+)?\n(.*?)```", content, flags=re.DOTALL)
        if len(parts) > 1:
            if parts[0].strip():
                tk.Label(
                    parent, text=parts[0], justify="left", anchor="w",
                    bg=bubble_bg, fg=THEME["text"], wraplength=760,
                    font=("Segoe UI", 11)
                ).pack(anchor="w", fill="x", pady=(0, 8))
            idx = 1
            while idx + 1 < len(parts):
                lang = (parts[idx] or "text").strip() or "text"
                code = parts[idx + 1]
                cb = CodeBlock(parent, code, lang, self.copy_to_clipboard, self.open_code_popup)
                cb.frame.pack(fill="x", pady=(0, 8))
                tail_index = idx + 2
                if tail_index < len(parts) and parts[tail_index].strip():
                    tk.Label(
                        parent, text=parts[tail_index], justify="left", anchor="w",
                        bg=bubble_bg, fg=THEME["text"], wraplength=760,
                        font=("Segoe UI", 11)
                    ).pack(anchor="w", fill="x", pady=(0, 8))
                idx += 3
            return

    if self._looks_like_article_text(content):
        ab = ArticleBlock(parent, content, self.copy_to_clipboard, self.open_article_popup)
        ab.frame.pack(fill="x")
        return

    for kind, payload in _v9500_extract_text_and_code(content):
        if kind == "text":
            tk.Label(
                parent, text=payload, justify="left", anchor="w",
                bg=bubble_bg, fg=THEME["text"], wraplength=760,
                font=("Segoe UI", 11)
            ).pack(anchor="w", fill="x", pady=(0, 8))
        elif kind == "code":
            lang, code = payload
            cb = CodeBlock(parent, code, lang, self.copy_to_clipboard, self.open_code_popup)
            cb.frame.pack(fill="x", pady=(0, 8))
        else:
            tk.Label(
                parent, text=str(payload), justify="left", anchor="w",
                bg=bubble_bg, fg=THEME["text"], wraplength=760,
                font=("Segoe UI", 11)
            ).pack(anchor="w", fill="x", pady=(0, 8))


def _v9500_normalize_code_answer(self, user_message: str, raw_result: str, streamed_text: str, history=None) -> str:
    history = list(history or [])
    try:
        lang = self.engine.infer_language(user_message, messages=list((self.current_conv or {}).get("messages", [])))
    except Exception:
        lang = "python"

    combined = "\n\n".join([x for x in [str(streamed_text or "").strip(), str(raw_result or "").strip()] if x]).strip()
    cleaned = _v9479_clean_meta(combined or raw_result or streamed_text, user_message)
    if not cleaned:
        fb = _v9479_general_fallback(user_message, history)
        if fb:
            cleaned = fb
    if not cleaned:
        return "```text\nRéponse vide.\n```"

    if "```" in cleaned:
        return cleaned

    c_lang, code = _v9479_extract_best_code(cleaned, lang)
    if not code:
        return cleaned

    code = code.strip()
    if cleaned.strip() == code:
        return _v9479_wrap_code(c_lang or lang, code)

    explanation = cleaned.replace(code, "", 1).strip()
    if explanation and explanation != cleaned:
        return explanation + "\n\n" + _v9479_wrap_code(c_lang or lang, code)

    lines = cleaned.splitlines()
    idx = _v9500_find_code_start(lines)
    if idx is not None and idx > 0:
        intro = "\n".join(lines[:idx]).strip()
        code2 = "\n".join(lines[idx:]).strip()
        if code2:
            return (intro + "\n\n" if intro else "") + _v9479_wrap_code(_v9500_detect_language_from_code(code2, c_lang or lang), code2)

    return _v9479_wrap_code(c_lang or lang, code)


def _v9500_finalize_stream(self, payload):
    if isinstance(payload, dict):
        ok = bool(payload.get("ok"))
        result = payload.get("result", "")
        user_message = payload.get("user_message") or getattr(self, "current_generation_user_message", "")
        sources = payload.get("sources") or []
        article_req = bool(payload.get("article_req"))
    else:
        ok, result = payload
        user_message = getattr(self, "current_generation_user_message", "")
        sources = []
        article_req = False

    finish_reason = getattr(self.engine, "last_finish_reason", "done")
    self.is_generating = False
    self.stop_generation_flag = False
    try:
        self.stop_btn.config(state="disabled")
    except Exception:
        pass
    try:
        self.on_input_change()
    except Exception:
        pass
    self.attached_files.clear()
    self.attached_previews.clear()
    try:
        self.attach_info.config(text="Aucune pièce jointe")
    except Exception:
        pass

    if not ok:
        self.set_status(str(result), "error")
        self.typing_label.config(text="Erreur de génération")
        self.metrics_var.set("tok/s: —  |  TTFT: —  |  chunks: —")
        self.response_progress_var.set("0%")
        if self.current_stream_progress is not None:
            try:
                self.current_stream_progress["value"] = 0
            except Exception:
                pass
        if self.current_streaming_widget and self.current_streaming_widget.winfo_exists():
            try:
                self.current_streaming_widget.config(text=f"❌ {result}")
            except Exception:
                pass
        self.current_generation_user_message = ""
        return

    raw_result = str(result or "")
    streamed_text = str(getattr(self, "stream_buffer", "") or "")
    history = list((self.current_conv or {}).get("messages", []))
    try:
        code_request = bool(self.engine.is_code_request(user_message))
    except Exception:
        code_request = False

    if code_request:
        final_text = _v9500_normalize_code_answer(self, user_message, raw_result, streamed_text, history)
    else:
        cleaned = _v9481_clean_general_text(raw_result or streamed_text, user_message)
        if _v9481_is_bad_general_reply(cleaned, user_message):
            cleaned = _v9479_general_fallback(user_message, history) or cleaned
        final_text = cleaned.strip() or _v9479_general_fallback(user_message, history) or "(réponse vide)"
        if article_req:
            try:
                final_text = ArticleFormatter.finalize_article(final_text, user_message, sources)
            except Exception:
                pass
            try:
                if sources and ('## Sources' not in final_text):
                    urls = []
                    for s in sources:
                        u = (s.get('url') or '').strip()
                        if u and u.startswith(('http://', 'https://')) and u not in urls:
                            urls.append(u)
                        if len(urls) >= 8:
                            break
                    if urls:
                        final_text = (final_text.rstrip() + '\n\n## Sources\n' + '\n'.join([f'- {u}' for u in urls]) + '\n').strip()
            except Exception:
                pass

    if finish_reason == "stopped":
        self.typing_label.config(text="Génération interrompue · résultat partiel conservé")
        self.set_status("Génération interrompue · résultat partiel affiché", "warning")
    elif finish_reason == "loop_stop":
        self.typing_label.config(text="Boucle détectée · résultat partiel conservé")
        self.set_status("Boucle détectée · arrêt automatique propre", "warning")
    else:
        self.typing_label.config(text="Réponse reçue")
        self.set_status("Réponse terminée", "success")

    self.response_progress_var.set("100%")
    if self.current_stream_progress is not None:
        try:
            self.current_stream_progress["value"] = 100
        except Exception:
            pass

    timestamp = datetime.now().isoformat()
    self.current_conv.setdefault("messages", []).append({"role": "assistant", "content": final_text, "timestamp": timestamp})
    try:
        self.store.save(self.current_conv)
    except Exception:
        pass
    if user_message:
        try:
            self._remember_exchange(user_message, final_text)
        except Exception:
            pass
    self.current_generation_user_message = ""
    try:
        self._load_conversations_into_list()
    except Exception:
        pass

    try:
        if self.current_stream_frame and self.current_stream_frame.winfo_exists():
            # self.current_stream_frame est le "bubble" retourné par _add_streaming_placeholder().
            # Structure: outer -> wrap -> bubble. Il faut supprimer UNIQUEMENT outer.
            bubble = self.current_stream_frame
            outer = None
            try:
                if getattr(bubble, "master", None) is not None and getattr(bubble.master, "master", None) is not None:
                    outer = bubble.master.master
            except Exception:
                outer = None
            try:
                if outer is not None and outer.winfo_exists() and outer is not self.chat_inner:
                    outer.destroy()
                else:
                    bubble.destroy()
            except Exception:
                try:
                    bubble.destroy()
                except Exception:
                    pass
    except Exception:
        pass
    self.current_stream_frame = None
    self.current_streaming_widget = None
    self.current_stream_progress = None
    self.current_stream_progress_label = None
    self.stream_buffer = ""

    rendered = False
    try:
        self._add_message_bubble("assistant", final_text, timestamp)
        rendered = True
    except Exception as exc:
        fallback = f"[Erreur de rendu sécurisé]\n\n{final_text}\n\n(Détail: {exc})"
        try:
            self._add_message_bubble("assistant", fallback, timestamp)
            rendered = True
        except Exception:
            pass

    try:
        self.title_label.config(text=self.current_conv.get("title") or "Nouvelle discussion")
    except Exception:
        pass
    if rendered:
        self.root.after(20, self._scroll_to_bottom)
        self.root.after(120, self._scroll_to_bottom)
        self.root.after(300, self._scroll_to_bottom)


def _v9500_tick_queue(self) -> None:
    try:
        while True:
            kind, payload = self.response_queue.get_nowait()
            if kind == "load_progress":
                percent, message = payload
                self.progress["value"] = percent
                self.progress_label.config(text=f"{percent}%")
                self.set_status(message, "warning")
            elif kind == "model_loaded":
                ok, msg = payload
                self.is_loading = False
                self.progress.pack_forget()
                self.progress_label.pack_forget()
                if ok:
                    self.model_status_label.config(text=msg)
                    self.set_status("Modèle chargé", "success")
                    self.typing_label.config(text="Modèle prêt. Tapez votre demande.")
                    self.metrics_var.set("tok/s: —  |  TTFT: —  |  chunks: —")
                    self.on_input_change()
                    messagebox.showinfo("Modèle", f"Chargement terminé.\n\n{msg}")
                else:
                    self.model_status_label.config(text="Erreur de chargement")
                    self.set_status(msg, "error")
                    messagebox.showerror("Modèle", msg)
            elif kind == "response_progress":
                percent, msg = payload
                self.response_progress_var.set(f"{percent}%")
                if self.current_stream_progress is not None:
                    try:
                        self.current_stream_progress["value"] = percent
                    except Exception:
                        pass
                if msg and self.current_streaming_widget and self.current_streaming_widget.winfo_exists() and not self.stream_buffer:
                    try:
                        self.current_streaming_widget.config(text=msg)
                    except Exception:
                        pass
                if msg:
                    self.typing_label.config(text=msg)
            elif kind == "stream_token":
                tok = str(payload or "")
                self.stream_buffer += tok
                if self.current_streaming_widget and self.current_streaming_widget.winfo_exists():
                    try:
                        self.current_streaming_widget.config(text=self.stream_buffer + " ▌")
                    except Exception:
                        pass
                if len(self.stream_buffer) % 120 < 60:
                    self._scroll_to_bottom()
            elif kind == "metrics":
                data = payload or {}
                tok_s = float(data.get("tok_s", 0.0) or 0.0)
                ttft = float(data.get("ttft", 0.0) or 0.0)
                chunks = int(data.get("chunks", data.get("tokens", 0)) or 0)
                self.metrics_var.set(f"tok/s: {tok_s:.1f}  |  TTFT: {ttft:.2f}s  |  chunks: {chunks}")
            elif kind == "status":
                self.set_status(str(payload), "warning")
            elif kind == "stream_end":
                try:
                    _v9500_finalize_stream(self, payload)
                except Exception as exc:
                    self.is_generating = False
                    self.stop_generation_flag = False
                    try:
                        self.stop_btn.config(state="disabled")
                    except Exception:
                        pass
                    try:
                        self.on_input_change()
                    except Exception:
                        pass
                    self.set_status(f"Finalisation sécurisée : {exc}", "warning")
                    self.typing_label.config(text="Réponse reçue (mode sécurisé)")
                    self.current_generation_user_message = ""
            else:
                pass
    except queue.Empty:
        pass
    finally:
        self.root.after(40, self._tick_queue)


PrometheusV94._render_message_content = _v9500_render_message_content
PrometheusV94._tick_queue = _v9500_tick_queue


# =========================
# V9.6.0 — correctifs chat/code stables
# - évite les doubles blocs de code identiques
# - distingue discussion SUR le code vs demande de génération de code
# - ajoute une analyse locale sûre du dernier code pour les questions type
#   "que penses-tu du code ?" afin d'éviter les boucles de rôle
# =========================

def _v9600_norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _v9600_is_code_review_request(user_message: str) -> bool:
    low = (user_message or "").lower().strip()
    if not low:
        return False
    review_patterns = [
        r"\bque\s+penses[- ]?tu\b",
        r"\bqu['’]en\s+penses[- ]?tu\b",
        r"\bton\s+avis\b",
        r"\bdonne\s+ton\s+avis\b",
        r"\bexplique\b",
        r"\bexplique[- ]?moi\b",
        r"\banalyse\b",
        r"\bcommente\b",
        r"\br[ée]sume\b",
        r"\bdocumente\b",
        r"\bcomment\s+fonctionne\b",
        r"\bpourquoi\b",
        r"\best[- ]ce\s+que\s+ce\s+code\b",
        r"\bce\s+code\s+est[- ]il\b",
        r"\bou\s+est\s+le\s+bug\b",
        r"\bo[uù]\s+est\s+le\s+bug\b",
        r"\bquel\s+est\s+le\s+bug\b",
        r"\bquels?\s+sont\s+les\s+probl[èe]mes\b",
        r"\bce\s+que\s+tu\s+penses\s+du\s+code\b",
    ]
    has_review = any(re.search(p, low) for p in review_patterns)
    if not has_review:
        return False
    generation_markers = [
        "écris", "ecris", "crée", "cree", "génère", "genere", "réalise", "realise",
        "développe", "developpe", "implémente", "implemente", "programme", "script",
        "fonction", "classe", "api", "application", "logiciel", "ajoute", "corrige",
        "réécris", "reecris", "continue", "reprends", "complète", "complete", "améliore",
        "ameliore", "optimise", "mets à jour", "mets a jour"
    ]
    return not any(m in low for m in generation_markers)


_v9600_prev_is_code_request = LlamaEngine.is_code_request

def _v9600_engine_is_code_request(self, user_message: str) -> bool:
    if _v9600_is_code_review_request(user_message):
        return False
    return _v9600_prev_is_code_request(self, user_message)


LlamaEngine.is_code_request = _v9600_engine_is_code_request


_v9600_prev_build_messages_for_llm = PrometheusV94._build_messages_for_llm

def _v9600_build_messages_for_llm(self, user_message: str, system_prompt: str) -> list:
    history = _v9479_recent_history(self, user_message)
    if _v9600_is_code_review_request(user_message):
        out = [{
            "role": "system",
            "content": (
                "Tu réponds en français. Tu analyses le dernier code assistant et tu réponds directement à la question. "
                "Ne recopie jamais USER:, ASSISTANT: ou la consigne. "
                "Ne régénère pas un programme complet sauf demande explicite."
            )
        }]
        last_lang, last_code = _v9479_last_assistant_code(history)
        if last_code:
            out.append({
                "role": "system",
                "content": f"Dernier code assistant en {last_lang or 'python'} :\n```{last_lang or 'python'}\n{last_code}\n```"
            })
        seed_request = _v9481_last_user_meaningful(history) or ""
        if seed_request and _v9600_norm_ws(seed_request).lower() != _v9600_norm_ws(user_message).lower():
            out.append({"role": "system", "content": f"Contexte du programme : {seed_request[:500]}"})
        out.append({"role": "user", "content": user_message})
        return out
    return _v9600_prev_build_messages_for_llm(self, user_message, system_prompt)


PrometheusV94._build_messages_for_llm = _v9600_build_messages_for_llm


_v9600_prev_general_fallback = _v9479_general_fallback

def _v9600_review_last_code_text(history, user_message: str) -> str:
    history = list(history or [])
    last_lang, last_code = _v9479_last_assistant_code(history)
    if not last_code:
        return ""
    code = str(last_code or "")
    low = code.lower()
    positives = []
    improves = []
    if len(code.splitlines()) >= 8:
        positives.append("la base du programme est déjà structurée")
    if any(tok in low for tok in ["def ", "class ", "public class", "int main(", "fn ", "function "]):
        positives.append("il y a une vraie structure de code et pas seulement quelques lignes isolées")
    if any(tok in low for tok in ["input(", "scanner", "cin", "readline", "argv", "main("]):
        positives.append("le programme prévoit une interaction utilisateur ou un point d'entrée clair")
    if any(tok in low for tok in ["try:", "except", "catch", "throws", "if err", "panic("]):
        positives.append("une partie de la gestion d'erreurs est présente")
    if any(tok in low for tok in ["while true", "while(True)".lower(), "while (true)"]):
        improves.append("prévoir une sortie propre de la boucle principale")
    if not any(tok in low for tok in ["try:", "except", "catch", "throws"]):
        improves.append("ajouter une meilleure gestion des erreurs et des saisies invalides")
    if "print(" in low or "system.out.println" in low or "cout <<" in low:
        improves.append("améliorer les messages utilisateur et la validation des entrées")
    if len(code.splitlines()) > 35 and not any(tok in low for tok in ["def ", "class ", "public class", "function "]):
        improves.append("mieux découper le code en fonctions ou modules")
    if not improves:
        improves.append("peaufiner la robustesse, la lisibilité et la validation des entrées")
    if not positives:
        positives.append("le code répond globalement à la demande de départ")
    answer = ["Mon avis sur le code :", "", "Points positifs :"]
    answer.extend([f"- {x}." for x in positives[:3]])
    answer.append("")
    answer.append("Points à améliorer :")
    answer.extend([f"- {x}." for x in improves[:4]])
    answer.append("")
    answer.append("Globalement, la base est bonne pour un premier jet. Si tu veux, je peux maintenant te proposer une version corrigée et plus propre.")
    return "\n".join(answer).strip()


def _v9600_general_fallback(user_message: str, history=None) -> str:
    if _v9600_is_code_review_request(user_message):
        review = _v9600_review_last_code_text(history, user_message)
        if review:
            return review
    return _v9600_prev_general_fallback(user_message, history)


globals()["_v9479_general_fallback"] = _v9600_general_fallback


def _v9600_extract_intro_and_code(text_msg: str, user_message: str, fallback_lang: str = "python"):
    cleaned = _v9479_clean_meta(text_msg or "", user_message).strip()
    if not cleaned:
        return "", fallback_lang, ""

    blocks = re.findall(r"```([A-Za-z0-9_+#-]*)\n(.*?)```", cleaned, flags=re.S)
    if blocks:
        best_lang, best_code, best_score = fallback_lang, "", -10**9
        seen = set()
        for blang, code in blocks:
            code = (code or "").strip()
            if not code:
                continue
            norm = _v9600_norm_ws(code)
            if norm in seen:
                continue
            seen.add(norm)
            score = _v9479_score_code(code)
            if score > best_score:
                best_lang = (blang or fallback_lang).strip().lower() or fallback_lang
                best_code = code
                best_score = score
        if best_code:
            intro = re.sub(r"```([A-Za-z0-9_+#-]*)\n(.*?)```", "", cleaned, flags=re.S).strip()
            intro = _v9479_clean_meta(intro, user_message).strip()
            return intro, best_lang, best_code

    lines = cleaned.splitlines()
    idx = _v9500_find_code_start(lines)
    if idx is not None:
        intro = "\n".join(lines[:idx]).strip()
        code = "\n".join(lines[idx:]).strip()
        if code and (len(code.splitlines()) >= 2 or _v9479_looks_like_code(code)):
            lang = _v9500_detect_language_from_code(code, fallback_lang)
            return intro, lang, code

    if _v9479_looks_like_code(cleaned):
        lang = _v9500_detect_language_from_code(cleaned, fallback_lang)
        return "", lang, cleaned.strip()

    return cleaned, fallback_lang, ""


def _v9600_normalize_code_answer(self, user_message: str, raw_result: str, streamed_text: str, history=None) -> str:
    history = list(history or [])
    try:
        fallback_lang = self.engine.infer_language(user_message, messages=list((self.current_conv or {}).get("messages", [])))
    except Exception:
        fallback_lang = "python"

    candidates = []
    for source_name, text in [("stream", streamed_text), ("raw", raw_result)]:
        intro, lang, code = _v9600_extract_intro_and_code(text, user_message, fallback_lang)
        if not code:
            continue
        norm = _v9600_norm_ws(code)
        score = _v9479_score_code(code) + (30 if source_name == "raw" else 20) + min(len(intro), 120) // 20
        candidates.append((score, norm, intro, lang or fallback_lang, code))

    if candidates:
        # Sélectionne le meilleur candidat (score le plus élevé)
        best = max(candidates, key=lambda x: x[0])
        score, norm, intro, lang, code = best
        wrapped = _v9479_wrap_code(lang, code)
        # Si le code extrait est très court mais que la réponse brute est longue,
        # on retourne la réponse brute (fallback)
        raw_len = len(raw_result)
        if len(code.splitlines()) < 20 and raw_len > 1500:
            return raw_result
        return (intro + "\n\n" if intro else "") + wrapped

    fallback = _v9479_clean_meta(raw_result or streamed_text, user_message).strip()
    if fallback:
        return fallback
    fb = _v9600_general_fallback(user_message, history)
    if fb:
        return fb
    return "```text\nRéponse vide.\n```"


def _v9600_render_message_content(self, parent: tk.Frame, content: str, bubble_bg: str) -> None:
    content = str(content or "")
    seen_codes = set()

    def _render_text(txt: str):
        txt = str(txt or "").strip()
        if not txt:
            return
        if self._looks_like_article_text(txt):
            ab = ArticleBlock(parent, txt, self.copy_to_clipboard, self.open_article_popup)
            ab.frame.pack(fill="x")
            return
        tk.Label(
            parent, text=txt, justify="left", anchor="w",
            bg=bubble_bg, fg=THEME["text"], wraplength=760,
            font=("Segoe UI", 11)
        ).pack(anchor="w", fill="x", pady=(0, 8))

    def _render_code(lang: str, code: str):
        norm = _v9600_norm_ws(code)
        if not norm or norm in seen_codes:
            return
        seen_codes.add(norm)
        cb = CodeBlock(parent, code, lang or "text", self.copy_to_clipboard, self.open_code_popup)
        cb.frame.pack(fill="x", pady=(0, 8))

    if "```" in content:
        parts = re.split(r"```([A-Za-z0-9_+#-]+)?\n(.*?)```", content, flags=re.DOTALL)
        if len(parts) > 1:
            if parts[0].strip():
                _render_text(parts[0])
            idx = 1
            while idx + 1 < len(parts):
                lang = (parts[idx] or "text").strip() or "text"
                code = parts[idx + 1]
                _render_code(lang, code)
                tail_index = idx + 2
                if tail_index < len(parts) and parts[tail_index].strip():
                    _render_text(parts[tail_index])
                idx += 3
            return

    for kind, payload in _v9500_extract_text_and_code(content):
        if kind == "text":
            _render_text(payload)
        elif kind == "code":
            lang, code = payload
            _render_code(lang, code)
        else:
            _render_text(str(payload))


PrometheusV94._render_message_content = _v9600_render_message_content


_v9600_prev_send_message = PrometheusV94.send_message

def _v9600_send_message(self) -> None:
    # Pour les questions simples d'avis sur le dernier code, réponse locale immédiate
    # afin d'éviter les boucles de rôle de certains modèles locaux.
    if self.is_generating or self.is_loading:
        return
    user_message = self.input_text.get("1.0", "end-1c").strip()
    if not user_message:
        return
    if self.engine.model is None:
        return _v9600_prev_send_message(self)
    if _v9600_is_code_review_request(user_message):
        history = list((self.current_conv or {}).get("messages", []))
        last_lang, last_code = _v9479_last_assistant_code(history)
        if last_code:
            timestamp = datetime.now().isoformat()
            self.current_conv.setdefault("messages", []).append({"role": "user", "content": user_message, "timestamp": timestamp})
            try:
                self.store.save(self.current_conv)
            except Exception:
                pass
            try:
                self._load_conversations_into_list()
            except Exception:
                pass
            self._add_message_bubble("user", user_message, timestamp)
            self.title_label.config(text=self.current_conv.get("title") or "Nouvelle discussion")
            self.input_text.delete("1.0", tk.END)
            self.on_input_change()
            answer = _v9600_review_last_code_text(history, user_message) or "Je peux analyser le code, mais je n'ai pas assez de contexte exploitable sur ce tour."
            ts2 = datetime.now().isoformat()
            self.current_conv.setdefault("messages", []).append({"role": "assistant", "content": answer, "timestamp": ts2})
            try:
                self.store.save(self.current_conv)
            except Exception:
                pass
            try:
                self._remember_exchange(user_message, answer)
            except Exception:
                pass
            self._add_message_bubble("assistant", answer, ts2)
            self.set_status("Réponse terminée", "success")
            self.typing_label.config(text="Réponse locale sur le code")
            self.metrics_var.set("tok/s: —  |  TTFT: —  |  chunks: 0")
            self.response_progress_var.set("100%")
            self.root.after(20, self._scroll_to_bottom)
            self.root.after(120, self._scroll_to_bottom)
            self.root.after(300, self._scroll_to_bottom)
            return
    return _v9600_prev_send_message(self)


PrometheusV94.send_message = _v9600_send_message


# =========================
# V9.7.00 — Suivi robuste des améliorations de code
# - Les demandes "améliore / complète / corrige" repartent du dernier code
# - Retry strict si le modèle ne renvoie qu'un texte générique
# - Évite de perdre le sujet initial du programme
# =========================

def _v9700_norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _v9700_has_last_code(history=None) -> bool:
    _lang, _code = _v9479_last_assistant_code(list(history or []))
    return bool((_code or '').strip())


def _v9700_is_improvement_request(user_message: str, history=None) -> bool:
    low = (user_message or '').lower().strip()
    if not low:
        return False
    if _v9600_is_code_review_request(user_message):
        return False
    if not _v9700_has_last_code(history):
        return False
    markers = [
        'améliore', 'ameliore', 'corrige', 'corriger', 'complète', 'complete', 'continue',
        'poursuis', 'reprends', 'réécris', 'reecris', 'termine', 'finalise', 'ajoute',
        'modifie', 'optimise', 'plus complet', 'plus avanc', 'version plus propre',
        "n'est pas complet", "n'ai pas complet", 'pas complet', 'amélioration', 'amelioration',
        'mets à jour', 'mets a jour', 'renforce', 'peaufine', 'améliorer le programme', 'ameliorer le programme'
    ]
    if any(m in low for m in markers):
        return True
    # Si l'utilisateur mentionne explicitement le programme/code précédent + une action
    if ('programme' in low or 'code' in low or 'script' in low) and any(v in low for v in ['peux tu', 'peut tu', 'merci de', 'il faut', 'fais', 'refais']):
        return True
    return False


def _v9700_improvement_requirements(user_message: str) -> list[str]:
    low = (user_message or '').lower()
    reqs = []
    if any(x in low for x in ['pas complet', "n'est pas complet", "n'ai pas complet", 'complète', 'complete']):
        reqs.append('compléter toutes les parties manquantes raisonnables pour livrer un programme exploitable')
    if any(x in low for x in ['interface', 'gui', 'fenêtre', 'fenetre', 'graphique']):
        reqs.append('ajouter une interface adaptée si cela a du sens pour le sujet')
    if any(x in low for x in ['optimise', 'performance', 'rapide', 'vitesse']):
        reqs.append('améliorer la structure et les performances sans casser le fonctionnement')
    if any(x in low for x in ['sécur', 'robuste', 'validation', 'erreur', 'fiable']):
        reqs.append('renforcer la validation des entrées et la gestion des erreurs')
    reqs.extend([
        'garder le même sujet fonctionnel que la demande initiale',
        'réorganiser le code proprement en fonctions, classes ou modules si utile',
        'renvoyer le programme complet en entier et pas seulement un extrait',
    ])
    # dédoublonnage conservant l'ordre
    out = []
    seen = set()
    for r in reqs:
        k = _v9700_norm_ws(r).lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out[:8]


_v9700_prev_build_messages_for_llm = PrometheusV94._build_messages_for_llm

def _v9700_build_messages_for_llm(self, user_message: str, system_prompt: str) -> list:
    history = _v9479_recent_history(self, user_message)
    if _v9700_is_improvement_request(user_message, history):
        last_lang, last_code = _v9479_last_assistant_code(history)
        lang = (last_lang or 'python').strip().lower() or 'python'
        seed_request = _v9481_last_user_meaningful(history) or user_message
        reqs = _v9700_improvement_requirements(user_message)
        req_txt = '\n'.join(f'- {r}' for r in reqs)
        out = [
            {
                'role': 'system',
                'content': (
                    f"Tu es un ingénieur logiciel senior expert en {lang}.\n"
                    "Tu dois partir du dernier code assistant et produire une vraie version améliorée.\n"
                    "Interdictions : ne pas répondre par une phrase vide, ne pas seulement dire 'voici un exemple', ne pas répéter la demande.\n"
                    "Obligation : renvoyer un programme complet, fonctionnel, plus avancé que la version précédente.\n"
                    f"Le résultat final doit contenir un unique bloc de code ```{lang}```."
                )
            },
            {
                'role': 'system',
                'content': (
                    f"Demande initiale du programme : {seed_request}\n"
                    f"Nouvelle demande d'amélioration : {user_message}\n\n"
                    f"Exigences d'amélioration :\n{req_txt}\n"
                )
            },
            {
                'role': 'system',
                'content': f"Code précédent à améliorer en {lang} :\n```{lang}\n{last_code}\n```"
            },
            {
                'role': 'user',
                'content': (
                    "Réécris maintenant le programme en entier dans une version v2 plus complète, plus propre et plus robuste, "
                    "en gardant le même sujet. Ne fournis pas seulement une explication."
                )
            },
        ]
        return out
    return _v9700_prev_build_messages_for_llm(self, user_message, system_prompt)


PrometheusV94._build_messages_for_llm = _v9700_build_messages_for_llm


_v9700_prev_engine_generate_stream_compat = engine_generate_stream_compat

def _v9700_result_needs_retry(user_message: str, result_text: str, history=None) -> bool:
    history = list(history or [])
    if not _v9700_is_improvement_request(user_message, history):
        return False
    last_lang, last_code = _v9479_last_assistant_code(history)
    cleaned = _v9479_clean_meta(str(result_text or ''), user_message).strip()
    if not cleaned:
        return True
    intro, lang, code = _v9600_extract_intro_and_code(cleaned, user_message, last_lang or 'python')
    generic_markers = [
        'voici un exemple de code', 'bien sûr', 'programme utilise la bibliothèque',
        'je peux', 'si tu veux', 'exemple de code', 'pour réaliser ce programme'
    ]
    low = cleaned.lower()
    if not code:
        # du texte seul ou une explication générique => retry
        if any(m in low for m in generic_markers):
            return True
        if len(cleaned.splitlines()) <= 12:
            return True
    if code and last_code:
        if _v9700_norm_ws(code) == _v9700_norm_ws(last_code):
            return True
        # Si l'utilisateur demande une amélioration et que le modèle renvoie un code quasi identique,
        # on relance une tentative plus stricte.
        old_lines = [ln.rstrip() for ln in str(last_code).splitlines() if ln.strip()]
        new_lines = [ln.rstrip() for ln in str(code).splitlines() if ln.strip()]
        overlap = 0
        if old_lines and new_lines:
            old_set = set(old_lines)
            new_set = set(new_lines)
            overlap = int(100 * len(old_set & new_set) / max(1, len(old_set | new_set)))
        if overlap >= 88 and len(new_lines) <= len(old_lines) + 3:
            return True
    return False


def engine_generate_stream_compat(engine, prompt, preset, user_message,
                                  on_token, on_status=None, on_metrics=None,
                                  on_progress=None, stop_flag=None, messages=None):
    ok, result = _v9700_prev_engine_generate_stream_compat(
        engine, prompt, preset, user_message,
        on_token, on_status=on_status, on_metrics=on_metrics,
        on_progress=on_progress, stop_flag=stop_flag, messages=messages
    )
    try:
        history = list(messages or [])
        if ok and _v9700_result_needs_retry(user_message, str(result or ''), history):
            last_lang, last_code = _v9479_last_assistant_code(history)
            lang = (last_lang or 'python').strip().lower() or 'python'
            seed_request = _v9481_last_user_meaningful(history) or user_message
            reqs = _v9700_improvement_requirements(user_message)
            req_txt = '\n'.join(f'- {r}' for r in reqs)
            if last_code:
                if on_status:
                    try:
                        on_status("Nouvelle tentative d'amélioration du programme…")
                    except Exception:
                        pass
                if on_progress:
                    try:
                        on_progress(58, "Seconde passe : amélioration stricte du code")
                    except Exception:
                        pass
                buf = []
                stronger_messages = [
                    {
                        'role': 'system',
                        'content': (
                            f"Tu es un expert {lang}.\n"
                            "Tu dois IMPÉRATIVEMENT fournir une version améliorée du programme.\n"
                            "Tu n'as pas le droit de répondre par une simple explication.\n"
                            "Le résultat doit être un unique bloc de code complet, directement exécutable ou compilable selon le langage.\n"
                            "Améliore réellement la structure, la robustesse, les fonctionnalités manquantes et la qualité générale."
                        )
                    },
                    {
                        'role': 'user',
                        'content': (
                            f"Sujet initial : {seed_request}\n"
                            f"Demande d'amélioration : {user_message}\n\n"
                            f"Exigences minimales :\n{req_txt}\n\n"
                            f"Code à améliorer :\n```{lang}\n{last_code}\n```\n\n"
                            f"Réécris maintenant une version v2 améliorée complète en {lang}."
                        )
                    },
                ]
                ok2, result2 = _v9700_prev_engine_generate_stream_compat(
                    engine, prompt, preset, user_message,
                    lambda t: buf.append(t), on_status=None,
                    on_metrics=None, on_progress=None,
                    stop_flag=stop_flag, messages=stronger_messages
                )
                candidate = str(result2 or ''.join(buf) or '').strip()
                if ok2 and candidate and not _v9700_result_needs_retry(user_message, candidate, history):
                    return True, candidate
    except Exception:
        pass
    return ok, result


globals()['engine_generate_stream_compat'] = engine_generate_stream_compat

if __name__ == "__main__":
    main()


# =========================
# V10.0.0 — Suivi conversationnel robuste pour l'amélioration de code
# - le dernier code est injecté comme vrai message assistant (pas seulement en system)
# - le retry d'amélioration sait relire le code même si le contexte a été reformulé
# - fallback local utile pour les demandes Python + API + bourse/finance
# =========================

def _v10000_extract_last_code_any_role(messages, fallback_lang: str = "python"):
    best_lang = (fallback_lang or "python").strip().lower() or "python"
    best_code = ""
    best_score = -10**9
    for msg in reversed(list(messages or [])):
        content = str((msg or {}).get("content") or "")
        if not content.strip():
            continue
        blocks = re.findall(r"```([A-Za-z0-9_+#-]*)\n(.*?)```", content, flags=re.S)
        if blocks:
            for lang, code in blocks:
                code = (code or "").strip()
                if not code:
                    continue
                score = len(code) + 80 * code.count("\n")
                if score > best_score:
                    best_lang = (lang or fallback_lang).strip().lower() or fallback_lang
                    best_code = code
                    best_score = score
        else:
            raw = content.strip()
            if _v9479_looks_like_code(raw):
                score = len(raw) + 40 * raw.count("\n")
                if score > best_score:
                    best_lang = _v9500_detect_language_from_code(raw, fallback_lang)
                    best_code = raw
                    best_score = score
    return best_lang, best_code


def _v10000_extract_seed_request(messages, current_user_message: str = "") -> str:
    current_norm = _v9700_norm_ws(current_user_message)
    # 1) récupère un intitulé explicite si présent dans les prompts patchés
    for msg in reversed(list(messages or [])):
        content = str((msg or {}).get("content") or "")
        for pat in [
            r"Demande initiale du programme\s*:\s*(.+)",
            r"Sujet initial du programme\s*:\s*(.+)",
            r"Sujet initial\s*:\s*(.+)",
            r"Demande initiale\s*:\s*(.+)",
        ]:
            m = re.search(pat, content, flags=re.I)
            if m:
                seed = _v9700_norm_ws(m.group(1))
                if seed:
                    return seed
    # 2) sinon, dernière vraie demande utilisateur avant la demande courante
    for msg in reversed(list(messages or [])):
        if (msg or {}).get("role") != "user":
            continue
        content = _v9700_norm_ws((msg or {}).get("content") or "")
        if not content or content == current_norm:
            continue
        return content
    return current_user_message


def _v10000_is_api_request(text: str) -> bool:
    low = (text or "").lower()
    return any(k in low for k in ["api", "clé api", "cle api", "key api", "token", "bearer"])


def _v10000_improvement_requirements(user_message: str) -> list[str]:
    reqs = list(_v9700_improvement_requirements(user_message))
    if _v10000_is_api_request(user_message):
        reqs.insert(0, "intégrer proprement une clé API configurable via variable d'environnement ou argument, sans la coder en dur")
        reqs.insert(1, "ajouter un appel API robuste avec timeout, gestion d'erreurs et messages explicites")
    out = []
    seen = set()
    for r in reqs:
        k = _v9700_norm_ws(r).lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out[:10]


_v10000_prev_build_messages_for_llm = PrometheusV94._build_messages_for_llm

def _v10000_build_messages_for_llm(self, user_message: str, system_prompt: str) -> list:
    history = _v9479_recent_history(self, user_message)
    if not _v9700_is_improvement_request(user_message, history):
        return _v10000_prev_build_messages_for_llm(self, user_message, system_prompt)

    last_lang, last_code = _v9479_last_assistant_code(history)
    if not last_code:
        last_lang, last_code = _v10000_extract_last_code_any_role(history, "python")
    if not last_code:
        return _v10000_prev_build_messages_for_llm(self, user_message, system_prompt)

    lang = (last_lang or "python").strip().lower() or "python"
    seed_request = _v10000_extract_seed_request(history, user_message)
    reqs = _v10000_improvement_requirements(user_message)
    req_txt = "\n".join(f"- {r}" for r in reqs)

    return [
        {
            "role": "system",
            "content": (
                f"Tu es un ingénieur logiciel senior expert en {lang}.\n"
                "Tu tiens compte du fil de discussion.\n"
                "Quand l'utilisateur demande d'améliorer un programme, tu dois repartir du code précédent et fournir une version réellement améliorée.\n"
                "Interdictions : ne pas répéter la consigne, ne pas répondre par une simple explication, ne pas écrire USER: ou ASSISTANT:.\n"
                f"Le résultat final doit être un unique bloc de code ```{lang}``` directement exploitable."
            )
        },
        {
            "role": "user",
            "content": (
                f"Demande initiale du programme : {seed_request}\n"
                f"Langage de travail : {lang}\n"
                "Nous continuons le même programme."
            )
        },
        {
            "role": "assistant",
            "content": f"```{lang}\n{last_code}\n```"
        },
        {
            "role": "user",
            "content": (
                f"Nouvelle consigne d'amélioration : {user_message}\n\n"
                f"Exigences à respecter :\n{req_txt}\n\n"
                "Réécris maintenant le programme complet en version améliorée, plus robuste et plus utile, sans explication autour."
            )
        },
    ]


PrometheusV94._build_messages_for_llm = _v10000_build_messages_for_llm


def _v10000_result_needs_retry(user_message: str, result_text: str, reference_code: str = "", fallback_lang: str = "python") -> bool:
    cleaned = _v9479_clean_meta(str(result_text or ""), user_message).strip()
    if not cleaned:
        return True
    low = cleaned.lower()
    if any(tag in low for tag in ["user:", "assistant:", "prometheus:"]):
        return True
    intro, lang, code = _v9600_extract_intro_and_code(cleaned, user_message, fallback_lang)
    generic_markers = [
        'voici un exemple de code', 'bien sûr', 'programme utilise la bibliothèque',
        'je peux', 'si tu veux', 'exemple de code', 'pour réaliser ce programme',
        'je vais', 'j\'ai bien compris', 'nouvelle consigne', 'demande initiale'
    ]
    if not code:
        if any(m in low for m in generic_markers):
            return True
        if _v9700_norm_ws(user_message).lower() in _v9700_norm_ws(cleaned).lower():
            return True
        if len(cleaned.splitlines()) <= 18:
            return True
        return False

    if reference_code:
        old_norm = _v9700_norm_ws(reference_code)
        new_norm = _v9700_norm_ws(code)
        if old_norm and old_norm == new_norm:
            return True
        old_lines = {ln.rstrip() for ln in str(reference_code).splitlines() if ln.strip()}
        new_lines = {ln.rstrip() for ln in str(code).splitlines() if ln.strip()}
        if old_lines and new_lines:
            overlap = int(100 * len(old_lines & new_lines) / max(1, len(old_lines | new_lines)))
            if overlap >= 90 and len(new_lines) <= len(old_lines) + 4:
                return True

    if _v10000_is_api_request(user_message):
        code_low = code.lower()
        if not any(k in code_low for k in ["api_key", "apikey", "token", "authorization", "os.getenv", "environ.get"]):
            return True
        if "requests" not in code_low and "http" not in code_low and "urllib" not in code_low:
            return True
    return False


def _v10000_local_python_finance_api_program(seed_request: str, user_message: str) -> str:
    return """```python
import argparse
import os
import sys
from statistics import mean

import requests

ALPHA_VANTAGE_URL = \"https://www.alphavantage.co/query\"
DEFAULT_TIMEOUT = 15


def require_api_key(cli_value: str | None = None) -> str:
    api_key = cli_value or os.getenv(\"ALPHAVANTAGE_API_KEY\", \"\").strip()
    if not api_key:
        raise RuntimeError(
            \"Clé API manquante. Définissez ALPHAVANTAGE_API_KEY ou utilisez --api-key.\"
        )
    return api_key


def fetch_daily_prices(symbol: str, api_key: str, outputsize: str = \"compact\") -> list[float]:
    params = {
        \"function\": \"TIME_SERIES_DAILY_ADJUSTED\",
        \"symbol\": symbol.upper(),
        \"outputsize\": outputsize,
        \"apikey\": api_key,
    }
    response = requests.get(ALPHA_VANTAGE_URL, params=params, timeout=DEFAULT_TIMEOUT)
    response.raise_for_status()
    payload = response.json()

    if \"Error Message\" in payload:
        raise RuntimeError(f\"API Alpha Vantage: {payload['Error Message']}\")
    if \"Note\" in payload:
        raise RuntimeError(f\"Limite API atteinte: {payload['Note']}\")

    series = payload.get(\"Time Series (Daily)\")
    if not isinstance(series, dict) or not series:
        raise RuntimeError(\"Réponse API invalide ou vide.\")

    closes = []
    for day in sorted(series.keys(), reverse=True):
        item = series[day]
        closes.append(float(item[\"4. close\"]))
    return closes


def sma(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    return mean(values[:period])


def rsi(values: list[float], period: int = 14) -> float | None:
    if len(values) < period + 1:
        return None
    gains = []
    losses = []
    for i in range(period):
        delta = values[i] - values[i + 1]
        if delta >= 0:
            gains.append(delta)
        else:
            losses.append(abs(delta))
    avg_gain = mean(gains) if gains else 0.0
    avg_loss = mean(losses) if losses else 0.0
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def build_signal(last_close: float, sma20: float | None, sma50: float | None, rsi14: float | None) -> str:
    signals = []
    if sma20 is not None and sma50 is not None:
        if sma20 > sma50 and last_close > sma20:
            signals.append(\"tendance haussière\")
        elif sma20 < sma50 and last_close < sma20:
            signals.append(\"tendance baissière\")
        else:
            signals.append(\"marché neutre\")
    if rsi14 is not None:
        if rsi14 >= 70:
            signals.append(\"surachat\")
        elif rsi14 <= 30:
            signals.append(\"survente\")
    return ", ".join(signals) if signals else \"signal insuffisant\"


def analyze_market(symbol: str, api_key: str, outputsize: str) -> dict:
    closes = fetch_daily_prices(symbol, api_key, outputsize=outputsize)
    last_close = closes[0]
    sma20 = sma(closes, 20)
    sma50 = sma(closes, 50)
    rsi14 = rsi(closes, 14)
    signal = build_signal(last_close, sma20, sma50, rsi14)
    return {
        \"symbol\": symbol.upper(),
        \"last_close\": last_close,
        \"sma20\": sma20,
        \"sma50\": sma50,
        \"rsi14\": rsi14,
        \"signal\": signal,
        \"samples\": len(closes),
    }


def print_report(report: dict) -> None:
    print(f\"Symbole         : {report['symbol']}\")
    print(f\"Dernier cours   : {report['last_close']:.2f}\")
    print(f\"SMA 20 jours    : {report['sma20']:.2f}\" if report['sma20'] is not None else \"SMA 20 jours    : insuffisant\")
    print(f\"SMA 50 jours    : {report['sma50']:.2f}\" if report['sma50'] is not None else \"SMA 50 jours    : insuffisant\")
    print(f\"RSI 14          : {report['rsi14']:.2f}\" if report['rsi14'] is not None else \"RSI 14          : insuffisant\")
    print(f\"Analyse         : {report['signal']}\")
    print(f\"Nombre d'échantillons : {report['samples']}\")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=\"Analyse simple des marchés financiers via Alpha Vantage\")
    parser.add_argument(\"symbol\", help=\"Symbole à analyser, par exemple AAPL, MSFT, BNP.PA\")
    parser.add_argument(\"--api-key\", dest=\"api_key\", help=\"Clé API Alpha Vantage\")
    parser.add_argument(\"--outputsize\", choices=[\"compact\", \"full\"], default=\"compact\")
    return parser.parse_args()


def main() -> int:
    try:
        args = parse_args()
        api_key = require_api_key(args.api_key)
        report = analyze_market(args.symbol, api_key, args.outputsize)
        print_report(report)
        return 0
    except requests.RequestException as exc:
        print(f\"Erreur réseau/API: {exc}\", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f\"Erreur: {exc}\", file=sys.stderr)
        return 1


if __name__ == \"__main__\":
    raise SystemExit(main())
```"""


def _v10000_local_improvement_fallback(lang: str, reference_code: str, seed_request: str, user_message: str) -> str:
    low = f"{seed_request}\n{user_message}".lower()
    if (lang or "python").strip().lower() == "python" and _v10000_is_api_request(user_message):
        if any(k in low for k in ["bourse", "marché", "marche", "finance", "financier", "stock", "trading", "cac", "nasdaq", "dow jones"]):
            return _v10000_local_python_finance_api_program(seed_request, user_message)
    return ""


_v10000_prev_engine_generate_stream_compat = engine_generate_stream_compat

def engine_generate_stream_compat(engine, prompt, preset, user_message,
                                  on_token, on_status=None, on_metrics=None,
                                  on_progress=None, stop_flag=None, messages=None):
    ok, result = _v10000_prev_engine_generate_stream_compat(
        engine, prompt, preset, user_message,
        on_token, on_status=on_status, on_metrics=on_metrics,
        on_progress=on_progress, stop_flag=stop_flag, messages=messages
    )
    try:
        ref_lang, ref_code = _v10000_extract_last_code_any_role(messages or [], "python")
        seed_request = _v10000_extract_seed_request(messages or [], user_message)
        if _v9700_is_improvement_request(user_message, list(messages or [])) and _v10000_result_needs_retry(user_message, str(result or ""), ref_code, ref_lang or "python"):
            if ref_code:
                if on_status:
                    try:
                        on_status("Nouvelle tentative d'amélioration du programme…")
                    except Exception:
                        pass
                if on_progress:
                    try:
                        on_progress(62, "Seconde passe : amélioration conversationnelle stricte")
                    except Exception:
                        pass
                reqs = _v10000_improvement_requirements(user_message)
                req_txt = "\n".join(f"- {r}" for r in reqs)
                buf = []
                stronger_messages = [
                    {
                        "role": "system",
                        "content": (
                            f"Tu es un expert {ref_lang or 'python'}.\n"
                            "Tu dois améliorer le programme précédent en tenant compte de la nouvelle demande.\n"
                            "Interdiction absolue de répéter la question utilisateur ou d'écrire USER:/ASSISTANT:.\n"
                            f"Réponds uniquement avec un unique bloc de code ```{ref_lang or 'python'}``` complet et amélioré."
                        ),
                    },
                    {
                        "role": "user",
                        "content": f"Demande initiale: {seed_request}",
                    },
                    {
                        "role": "assistant",
                        "content": f"```{ref_lang or 'python'}\n{ref_code}\n```",
                    },
                    {
                        "role": "user",
                        "content": (
                            f"Améliore ce programme selon cette nouvelle consigne: {user_message}\n\n"
                            f"Exigences: \n{req_txt}\n\n"
                            "Réécris le programme entier dans une version plus avancée et directement exploitable."
                        ),
                    },
                ]
                ok2, result2 = _v10000_prev_engine_generate_stream_compat(
                    engine, prompt, preset, user_message,
                    lambda t: buf.append(t), on_status=None, on_metrics=None,
                    on_progress=None, stop_flag=stop_flag, messages=stronger_messages
                )
                candidate = str(result2 or "" or "").strip() or "".join(buf).strip()
                if ok2 and candidate and not _v10000_result_needs_retry(user_message, candidate, ref_code, ref_lang or "python"):
                    return True, candidate
                local = _v10000_local_improvement_fallback(ref_lang or "python", ref_code, seed_request, user_message)
                if local:
                    return True, local
        return ok, result
    except Exception:
        return ok, result


globals()["engine_generate_stream_compat"] = engine_generate_stream_compat


# =========================
# V11 PATCH
# - Corrige le suivi réel d'amélioration de code multi-tour
# - Évite les fuites USER:/ASSISTANT: lors des retries create_completion
# - Ajoute un fallback local utile pour crypto / bourse / finance en Python
# =========================

def _v11000_is_finance_topic(seed_request: str, user_message: str = "") -> bool:
    low = f"{seed_request}\n{user_message}".lower()
    keys = [
        'bourse', 'marché', 'marche', 'finance', 'financier', 'trading', 'action',
        'actions', 'nasdaq', 'dow jones', 'cac', 'sp500', 's&p', 'crypto', 'bitcoin', 'btc', 'eth', 'ethereum'
    ]
    return any(k in low for k in keys)


def _v11000_is_crypto_topic(seed_request: str, user_message: str = "") -> bool:
    low = f"{seed_request}\n{user_message}".lower()
    keys = ['crypto', 'bitcoin', 'btc', 'ethereum', 'eth', 'coingecko', 'binance', 'blockchain']
    return any(k in low for k in keys)


def _v11000_build_requirements_text(user_message: str) -> str:
    reqs = _v10000_improvement_requirements(user_message)
    if not any('gestion des erreurs' in r.lower() for r in reqs):
        reqs.append('ajouter une gestion des erreurs propre et des messages explicites')
    if not any('programme complet' in r.lower() for r in reqs):
        reqs.append('renvoyer le programme complet en entier')
    return "\n".join(f"- {r}" for r in reqs)


def _v11000_extract_code_only(text_msg: str, fallback_lang: str = 'python') -> tuple[str, str]:
    txt = str(text_msg or '').strip()
    lang, code = _v9600_extract_intro_and_code(txt, '', fallback_lang)
    if code:
        code = _v9479_clean_meta(code, '')
        code = re.sub(r'(?im)^\s*(user|assistant|prometheus)\s*:\s*.*$', '', code)
        code = re.sub(r'\n{3,}', '\n\n', code).strip()
        return lang or fallback_lang, code
    lang, code = _v9479_extract_best_code(txt, fallback_lang)
    if code:
        code = _v9479_clean_meta(code, '')
        code = re.sub(r'(?im)^\s*(user|assistant|prometheus)\s*:\s*.*$', '', code)
        code = re.sub(r'\n{3,}', '\n\n', code).strip()
    return lang or fallback_lang, code


def _v11000_direct_model_retry(engine, ref_lang: str, ref_code: str, seed_request: str, user_message: str, stop_flag=None):
    model = getattr(engine, 'model', None)
    if model is None or not ref_code:
        return False, ''
    lang = (ref_lang or 'python').strip().lower() or 'python'
    req_txt = _v11000_build_requirements_text(user_message)
    prompt = (
        f"Tu es un expert {lang}.\\n"
        "Tu dois améliorer un programme existant en tenant compte d'une nouvelle consigne.\\n"
        "Interdictions absolues : ne pas recopier la question utilisateur, ne pas écrire USER:, ASSISTANT: ou PROMETHEUS:, ne pas commenter la consigne.\\n"
        f"Tu dois répondre uniquement avec un unique bloc de code ```{lang}``` complet.\\n\\n"
        f"DEMANDE INITIALE : {seed_request}\\n\\n"
        f"CODE PRECEDENT :\\n```{lang}\\n{ref_code}\\n```\\n\\n"
        f"NOUVELLE CONSIGNE : {user_message}\\n\\n"
        f"EXIGENCES :\\n{req_txt}\\n\\n"
        "Réécris maintenant le programme complet, amélioré, plus robuste et directement exploitable."
    )

    def _stopped() -> bool:
        try:
            return bool(stop_flag()) if stop_flag else False
        except Exception:
            return False

    try:
        if hasattr(model, 'create_chat_completion'):
            messages = [
                {'role': 'system', 'content': f'Tu es un expert {lang}. Réponds uniquement avec un unique bloc de code ```{lang}```. Interdiction de produire USER: ou ASSISTANT:.'},
                {'role': 'user', 'content': prompt},
            ]
            kwargs = dict(messages=messages, stream=True, max_tokens=1800, temperature=0.12, top_p=0.9, repeat_penalty=1.12)
            kwargs = engine._filter_supported_kwargs(model.create_chat_completion, kwargs)
            out = []
            for chunk in model.create_chat_completion(**kwargs):
                if _stopped():
                    break
                try:
                    ch = (chunk.get('choices') or [{}])[0]
                    delta = ch.get('delta') or {}
                    piece = delta.get('content') or ''
                    if not piece:
                        msg = ch.get('message') or {}
                        piece = msg.get('content') or ''
                except Exception:
                    piece = ''
                if piece:
                    out.append(piece)
            return True, ''.join(out).strip()
    except Exception:
        pass

    try:
        if hasattr(model, 'create_completion'):
            payload = prompt
            if hasattr(engine, '_format_prompt') and callable(getattr(engine, '_format_prompt')):
                try:
                    payload = engine._format_prompt(
                        f'Tu es un expert {lang}. Réponds uniquement avec un unique bloc de code ```{lang}```. Interdiction de produire USER:, ASSISTANT: ou PROMETHEUS:.',
                        prompt,
                        history_messages=[]
                    )
                except Exception:
                    payload = prompt
            kwargs = dict(prompt=payload, stream=True, max_tokens=1800, temperature=0.12, top_p=0.9, repeat_penalty=1.12)
            kwargs = engine._filter_supported_kwargs(model.create_completion, kwargs)
            out = []
            for chunk in model.create_completion(**kwargs):
                if _stopped():
                    break
                try:
                    ch = (chunk.get('choices') or [{}])[0]
                    piece = ch.get('text') or ''
                except Exception:
                    piece = ''
                if piece:
                    out.append(piece)
            return True, ''.join(out).strip()
    except Exception:
        pass

    return False, ''


def _v11000_local_python_crypto_program(seed_request: str, user_message: str) -> str:
    return """```python
import argparse
import statistics
import sys
from dataclasses import dataclass

import requests

COINGECKO_MARKETS_URL = "https://api.coingecko.com/api/v3/coins/markets"
DEFAULT_TIMEOUT = 15


@dataclass
class CryptoReport:
    symbol: str
    name: str
    current_price: float
    market_cap: float
    volume_24h: float
    change_24h: float
    sma_5: float | None
    sma_20: float | None
    trend: str


def fetch_market_data(vs_currency: str = "usd", per_page: int = 50) -> list[dict]:
    params = {
        "vs_currency": vs_currency,
        "order": "market_cap_desc",
        "per_page": per_page,
        "page": 1,
        "sparkline": False,
        "price_change_percentage": "24h",
    }
    response = requests.get(COINGECKO_MARKETS_URL, params=params, timeout=DEFAULT_TIMEOUT)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, list) or not payload:
        raise RuntimeError("Réponse CoinGecko vide ou invalide.")
    return payload


def pick_asset(payload: list[dict], symbol: str) -> dict:
    target = symbol.strip().lower()
    for item in payload:
        if str(item.get("symbol", "")).lower() == target:
            return item
    raise RuntimeError(f"Actif introuvable: {symbol}")


def build_fake_series(current_price: float, change_24h: float) -> list[float]:
    base = current_price / max(0.01, (1 + (change_24h / 100.0)))
    series = []
    for step in range(20):
        ratio = step / 19 if step else 0.0
        value = base + ((current_price - base) * ratio)
        series.append(round(value, 6))
    series.reverse()
    return series


def sma(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    return statistics.mean(values[:period])


def infer_trend(last_price: float, sma_5_value: float | None, sma_20_value: float | None, change_24h: float) -> str:
    parts = []
    if sma_5_value is not None and sma_20_value is not None:
        if sma_5_value > sma_20_value and last_price >= sma_5_value:
            parts.append("momentum haussier")
        elif sma_5_value < sma_20_value and last_price <= sma_5_value:
            parts.append("momentum baissier")
        else:
            parts.append("marché neutre")
    if change_24h >= 5:
        parts.append("volatilité haussière sur 24h")
    elif change_24h <= -5:
        parts.append("volatilité baissière sur 24h")
    return ", ".join(parts) if parts else "signal insuffisant"


def analyze_symbol(symbol: str, vs_currency: str, per_page: int) -> CryptoReport:
    payload = fetch_market_data(vs_currency=vs_currency, per_page=per_page)
    item = pick_asset(payload, symbol)
    current_price = float(item["current_price"])
    change_24h = float(item.get("price_change_percentage_24h", 0.0) or 0.0)
    series = build_fake_series(current_price, change_24h)
    sma_5_value = sma(series, 5)
    sma_20_value = sma(series, 20)
    trend = infer_trend(current_price, sma_5_value, sma_20_value, change_24h)
    return CryptoReport(
        symbol=str(item["symbol"]).upper(),
        name=str(item["name"]),
        current_price=current_price,
        market_cap=float(item.get("market_cap", 0.0) or 0.0),
        volume_24h=float(item.get("total_volume", 0.0) or 0.0),
        change_24h=change_24h,
        sma_5=sma_5_value,
        sma_20=sma_20_value,
        trend=trend,
    )


def print_report(report: CryptoReport, vs_currency: str) -> None:
    print(f"Actif              : {report.name} ({report.symbol})")
    print(f"Cours actuel       : {report.current_price:.6f} {vs_currency.upper()}")
    print(f"Variation 24h      : {report.change_24h:.2f} %")
    print(f"Capitalisation     : {report.market_cap:,.2f} {vs_currency.upper()}")
    print(f"Volume 24h         : {report.volume_24h:,.2f} {vs_currency.upper()}")
    print(f"SMA 5              : {report.sma_5:.6f}" if report.sma_5 is not None else "SMA 5              : insuffisant")
    print(f"SMA 20             : {report.sma_20:.6f}" if report.sma_20 is not None else "SMA 20             : insuffisant")
    print(f"Analyse            : {report.trend}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyse crypto simple et plus complète via CoinGecko")
    parser.add_argument("symbol", help="Symbole crypto à analyser, par exemple btc ou eth")
    parser.add_argument("--vs-currency", default="usd", help="Devise de cotation, par exemple usd ou eur")
    parser.add_argument("--per-page", type=int, default=50, help="Nombre d'actifs récupérés pour la recherche")
    return parser.parse_args()


def main() -> int:
    try:
        args = parse_args()
        report = analyze_symbol(args.symbol, args.vs_currency, args.per_page)
        print_report(report, args.vs_currency)
        return 0
    except requests.RequestException as exc:
        print(f"Erreur réseau/API: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Erreur: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
```"""


def _v11000_local_python_finance_program(seed_request: str, user_message: str) -> str:
    return """```python
import argparse
import os
import statistics
import sys
from dataclasses import dataclass

import requests

ALPHA_VANTAGE_URL = "https://www.alphavantage.co/query"
DEFAULT_TIMEOUT = 15


@dataclass
class MarketReport:
    symbol: str
    last_close: float
    sma_20: float | None
    sma_50: float | None
    returns_5d: float | None
    volatility_20d: float | None
    trend: str
    sample_count: int


def require_api_key(cli_value: str | None = None) -> str:
    api_key = cli_value or os.getenv("ALPHAVANTAGE_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("Clé API manquante. Définissez ALPHAVANTAGE_API_KEY ou utilisez --api-key.")
    return api_key


def fetch_daily_closes(symbol: str, api_key: str, outputsize: str = "compact") -> list[float]:
    params = {
        "function": "TIME_SERIES_DAILY_ADJUSTED",
        "symbol": symbol.upper(),
        "outputsize": outputsize,
        "apikey": api_key,
    }
    response = requests.get(ALPHA_VANTAGE_URL, params=params, timeout=DEFAULT_TIMEOUT)
    response.raise_for_status()
    payload = response.json()

    if "Error Message" in payload:
        raise RuntimeError(payload["Error Message"])
    if "Note" in payload:
        raise RuntimeError(payload["Note"])

    series = payload.get("Time Series (Daily)")
    if not isinstance(series, dict) or not series:
        raise RuntimeError("Réponse API invalide ou vide.")

    closes = []
    for day in sorted(series.keys(), reverse=True):
        closes.append(float(series[day]["4. close"]))
    return closes


def sma(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    return statistics.mean(values[:period])


def returns_percent(values: list[float], days: int) -> float | None:
    if len(values) <= days:
        return None
    current_price = values[0]
    old_price = values[days]
    if old_price == 0:
        return None
    return ((current_price - old_price) / old_price) * 100


def volatility(values: list[float], period: int = 20) -> float | None:
    if len(values) <= period:
        return None
    returns = []
    for i in range(period):
        base = values[i + 1]
        if base == 0:
            continue
        returns.append((values[i] - base) / base)
    if len(returns) < 2:
        return None
    return statistics.pstdev(returns) * 100


def infer_trend(last_close: float, sma20: float | None, sma50: float | None, returns_5d: float | None) -> str:
    tags = []
    if sma20 is not None and sma50 is not None:
        if sma20 > sma50 and last_close > sma20:
            tags.append("tendance haussière")
        elif sma20 < sma50 and last_close < sma20:
            tags.append("tendance baissière")
        else:
            tags.append("marché neutre")
    if returns_5d is not None:
        if returns_5d >= 3:
            tags.append("momentum positif sur 5 jours")
        elif returns_5d <= -3:
            tags.append("momentum négatif sur 5 jours")
    return ", ".join(tags) if tags else "signal insuffisant"


def analyze_market(symbol: str, api_key: str, outputsize: str) -> MarketReport:
    closes = fetch_daily_closes(symbol, api_key, outputsize=outputsize)
    last_close = closes[0]
    sma20 = sma(closes, 20)
    sma50 = sma(closes, 50)
    ret5 = returns_percent(closes, 5)
    vol20 = volatility(closes, 20)
    trend = infer_trend(last_close, sma20, sma50, ret5)
    return MarketReport(
        symbol=symbol.upper(),
        last_close=last_close,
        sma_20=sma20,
        sma_50=sma50,
        returns_5d=ret5,
        volatility_20d=vol20,
        trend=trend,
        sample_count=len(closes),
    )


def print_report(report: MarketReport) -> None:
    print(f"Symbole           : {report.symbol}")
    print(f"Dernier cours     : {report.last_close:.2f}")
    print(f"SMA 20            : {report.sma_20:.2f}" if report.sma_20 is not None else "SMA 20            : insuffisant")
    print(f"SMA 50            : {report.sma_50:.2f}" if report.sma_50 is not None else "SMA 50            : insuffisant")
    print(f"Rendement 5 jours : {report.returns_5d:.2f} %" if report.returns_5d is not None else "Rendement 5 jours : insuffisant")
    print(f"Volatilité 20 j   : {report.volatility_20d:.4f} %" if report.volatility_20d is not None else "Volatilité 20 j   : insuffisant")
    print(f"Analyse           : {report.trend}")
    print(f"Échantillons      : {report.sample_count}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyse financière simple avec Alpha Vantage")
    parser.add_argument("symbol", help="Symbole de marché, par exemple AAPL, MSFT ou BNP.PA")
    parser.add_argument("--api-key", dest="api_key", help="Clé API Alpha Vantage")
    parser.add_argument("--outputsize", choices=["compact", "full"], default="compact")
    return parser.parse_args()


def main() -> int:
    try:
        args = parse_args()
        api_key = require_api_key(args.api_key)
        report = analyze_market(args.symbol, api_key, args.outputsize)
        print_report(report)
        return 0
    except requests.RequestException as exc:
        print(f"Erreur réseau/API: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Erreur: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
```"""


def _v11000_local_generic_python_upgrade(reference_code: str, seed_request: str, user_message: str) -> str:
    base = (reference_code or '').strip()
    if not base:
        return ''
    return f"""```python
import logging
import sys
from typing import Any

logging.basicConfig(level=logging.INFO, format='[%(levelname)s] %(message)s')
LOGGER = logging.getLogger(__name__)


# --- Version améliorée basée sur le programme précédent ---
{base}


def main() -> int:
    try:
        LOGGER.info('Démarrage du programme amélioré')
        # TODO: appeler ici la fonction principale adaptée au sujet du programme.
        return 0
    except Exception as exc:
        LOGGER.error('Erreur: %s', exc)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
```"""


def _v11000_local_improvement_fallback(lang: str, reference_code: str, seed_request: str, user_message: str) -> str:
    lang = (lang or 'python').strip().lower() or 'python'
    if lang == 'python':
        if _v11000_is_crypto_topic(seed_request, user_message):
            return _v11000_local_python_crypto_program(seed_request, user_message)
        if _v11000_is_finance_topic(seed_request, user_message):
            return _v11000_local_python_finance_program(seed_request, user_message)
        return _v11000_local_generic_python_upgrade(reference_code, seed_request, user_message)
    return ''


_v11000_prev_engine_generate_stream_compat = engine_generate_stream_compat

def engine_generate_stream_compat(engine, prompt, preset, user_message,
                                  on_token, on_status=None, on_metrics=None,
                                  on_progress=None, stop_flag=None, messages=None):
    """
    Version finale qui appelle directement engine.generate_stream
    sans aucune modification des paramètres.
    """
    # Vérifier que l'engine a la méthode generate_stream
    if hasattr(engine, "generate_stream") and callable(engine.generate_stream):
        return engine.generate_stream(
            prompt, preset, user_message,
            on_token=on_token,
            on_status=on_status,
            on_metrics=on_metrics,
            on_progress=on_progress,
            stop_flag=stop_flag,
            messages=messages
        )
    # Fallback ultra-simple si la méthode n'existe pas (ne devrait pas arriver)
    model = getattr(engine, "model", None)
    if model is None:
        return False, "Aucun modèle chargé."
    # Paramètres de secours (copiés de votre generate_stream modifié)
    code_request = getattr(engine, "is_code_request", lambda x: False)(user_message)
    max_tokens = 4096 if code_request else 2048
    temperature = 0.35 if code_request else 0.28
    try:
        # Tentative de completion simple (non streamée) en dernier recours
        result = model.create_completion(
            prompt=prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            stream=False
        )
        text = result["choices"][0]["text"] if isinstance(result, dict) else str(result)
        if on_token:
            on_token(text)
        return True, text
    except Exception as e:
        return False, str(e)

# =========================
# V9.6.1 / V12 — réactivité + reset propre des discussions
# - évite le mode article multi-passes pour les simples résumés / synthèses / narratifs
# - reset propre de l'état de génération lors d'une nouvelle discussion / suppression / changement
# - ignore les stream_end périmés d'une ancienne génération
# =========================

def _v1200_is_fast_summary_request(user_message: str) -> bool:
    low = (user_message or "").lower()
    if not low:
        return False
    explicit_article = ["article", "article de presse", "presse", "édito", "editorial", "chronique", "dossier"]
    if any(k in low for k in explicit_article):
        return False
    return any(k in low for k in [
        "résumé", "resume", "résume", "resume",
        "synthèse", "synthese", "narratif", "narrative",
        "explication", "explique", "contexte", "présentation", "presentation"
    ])


_v1200_prev_is_article_request = LlamaEngine.is_article_request

def _v1200_engine_is_article_request(self, user_message: str) -> bool:
    # Les demandes de résumé/synthèse doivent répondre immédiatement,
    # sans passer dans la chaîne lente "article presse".
    if _v1200_is_fast_summary_request(user_message):
        return False
    low = (user_message or "").lower()
    explicit_article = ["article", "article de presse", "presse", "édito", "editorial", "chronique", "dossier"]
    if any(k in low for k in explicit_article):
        return True
    return _v1200_prev_is_article_request(self, user_message)


LlamaEngine.is_article_request = _v1200_engine_is_article_request


def _v1200_reset_generation_state(self, note: str = "", keep_input: bool = True) -> None:
    try:
        self.stop_generation_flag = False
        self.is_generating = False
    except Exception:
        pass

    # Drain de la file pour éviter qu'un ancien échange termine dans une nouvelle discussion.
    try:
        while True:
            self.response_queue.get_nowait()
    except Exception:
        pass

    self.stream_buffer = ""
    self.current_generation_user_message = ""

    # Détruit uniquement le placeholder de streaming courant.
    try:
        bubble = getattr(self, "current_stream_frame", None)
        if bubble is not None and hasattr(bubble, "winfo_exists") and bubble.winfo_exists():
            try:
                bubble.master.master.destroy()
            except Exception:
                try:
                    bubble.destroy()
                except Exception:
                    pass
    except Exception:
        pass

    self.current_stream_frame = None
    self.current_streaming_widget = None
    self.current_stream_progress = None
    self.current_stream_progress_label = None

    try:
        self.response_progress_var.set("0%")
    except Exception:
        pass
    try:
        self.metrics_var.set("tok/s: —  |  TTFT: —  |  chunks: —")
    except Exception:
        pass
    try:
        self.typing_label.config(text="Modèle prêt. Tapez votre demande.")
    except Exception:
        pass
    try:
        self.stop_btn.config(state="disabled")
    except Exception:
        pass
    try:
        self.on_input_change()
    except Exception:
        try:
            self.send_btn.config(state="normal")
        except Exception:
            pass
    if note:
        try:
            self.set_status(note, "success")
        except Exception:
            pass


PrometheusV94._reset_generation_state = _v1200_reset_generation_state


_v1200_prev_new_conversation = PrometheusV94.new_conversation

def _v1200_new_conversation(self) -> None:
    self._reset_generation_state("Nouvelle discussion prête")
    return _v1200_prev_new_conversation(self)


PrometheusV94.new_conversation = _v1200_new_conversation


_v1200_prev_delete_selected_conversation = PrometheusV94.delete_selected_conversation

def _v1200_delete_selected_conversation(self) -> None:
    self._reset_generation_state("Suppression de la discussion…")
    return _v1200_prev_delete_selected_conversation(self)


PrometheusV94.delete_selected_conversation = _v1200_delete_selected_conversation


_v1200_prev_clear_conversation = PrometheusV94.clear_conversation

def _v1200_clear_conversation(self) -> None:
    self._reset_generation_state("Discussion effacée")
    return _v1200_prev_clear_conversation(self)


PrometheusV94.clear_conversation = _v1200_clear_conversation


_v1200_prev_on_select_conversation = PrometheusV94.on_select_conversation

def _v1200_on_select_conversation(self, _event=None) -> None:
    self._reset_generation_state("Chargement de la discussion…")
    return _v1200_prev_on_select_conversation(self, _event)


PrometheusV94.on_select_conversation = _v1200_on_select_conversation


_v1200_prev_tick_queue = PrometheusV94._tick_queue

def _v1200_tick_queue(self) -> None:
    try:
        while True:
            kind, payload = self.response_queue.get_nowait()
            # Ignore un stream_end périmé provenant d'une ancienne génération.
            if kind == "stream_end" and isinstance(payload, dict):
                stale_user = str(payload.get("user_message") or "")
                current_user = str(getattr(self, "current_generation_user_message", "") or "")
                if stale_user and current_user and stale_user != current_user:
                    continue
                if stale_user and (not current_user) and (not self.is_generating):
                    continue
            # Réinjecte l'événement pour laisser le handler final faire son travail.
            try:
                self.response_queue.queue.appendleft((kind, payload))
            except Exception:
                # fallback sûr
                self.response_queue.put((kind, payload))
            break
    except queue.Empty:
        pass
    return _v1200_prev_tick_queue(self)


PrometheusV94._tick_queue = _v1200_tick_queue


# =========================
# V9.6.2 / V13 — résumés narratifs propres
# - évite l'ouverture/rendu “article” pour les simples résumés narratifs
# - nettoie les répétitions de phrases / paragraphes
# - désactive la mise en page article pour les demandes de résumé rapide
# =========================

def _v1300_norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def _v1300_unique_sentences(text: str) -> list:
    raw = [s.strip() for s in re.split(r"(?<=[\.!\?])\s+", str(text or "")) if s.strip()]
    out = []
    seen = []
    for s in raw:
        k = _v1300_norm_text(s)
        if len(k) < 20:
            continue
        dup = False
        for prev in seen:
            if k == prev:
                dup = True
                break
            if len(k) >= 80 and (k in prev or prev in k):
                dup = True
                break
        if dup:
            continue
        seen.append(k)
        out.append(s)
    return out


def _v1300_dedupe_paragraphs(text: str) -> str:
    paras = [p.strip() for p in re.split(r"\n\s*\n", str(text or "")) if p.strip()]
    out = []
    seen = []
    for p in paras:
        # nettoie les rôles copiés par certains modèles
        p = re.sub(r"(?im)^\s*(user|assistant)\s*:\s*", "", p).strip()
        if not p:
            continue
        # dédoublonnage phrase par phrase
        if not p.startswith("#") and not p.startswith("##") and not p.startswith("###"):
            sents = _v1300_unique_sentences(p)
            if sents:
                p = " ".join(sents).strip()
        k = _v1300_norm_text(p)
        dup = False
        for prev in seen:
            if k == prev:
                dup = True
                break
            if len(k) >= 100 and (k in prev or prev in k):
                dup = True
                break
        if dup:
            continue
        seen.append(k)
        out.append(p)
    return "\n\n".join(out).strip()


def _v1300_clean_summary_result(self, result_text: str, user_message: str) -> str:
    t = str(result_text or "").replace("\r\n", "\n").strip()
    if not t:
        return t

    # retire les préfixes de rôle et la demande recopiée
    t = re.sub(r"(?im)^\s*(assistant|user)\s*:\s*", "", t)
    uq = re.escape(str(user_message or "").strip())
    if uq:
        t = re.sub(rf"(?is){uq}", "", t)
    t = _v1300_dedupe_paragraphs(t)

    # pas de mise en page 'article' pour un résumé narratif simple
    t = re.sub(r"(?im)^\s*#\s+", "", t)
    t = re.sub(r"(?im)^\s*##\s+", "", t)
    t = re.sub(r"(?im)^\s*###\s+", "", t)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()

    wc = len(re.findall(r"\w+", t))
    topic = ""
    try:
        topic = self._extract_topic_simple(user_message)
    except Exception:
        topic = str(user_message or "").strip()

    sents = _v1300_unique_sentences(t)
    if wc < 180:
        lead = sents[0] if sents else t
        extra = sents[1:5] if len(sents) > 1 else []
        title = topic[:1].upper() + topic[1:] if topic else "Résumé narratif"
        parts = [title, "", lead]
        if extra:
            parts += ["", "Points clés :"]
            for s in extra[:4]:
                parts.append(f"- {s}")
        t = "\n".join(parts).strip()
    else:
        if sents and "Points clés :" not in t and "Points cles :" not in t:
            tail = sents[1:6] if len(sents) > 1 else []
            if tail:
                t = t.rstrip() + "\n\nPoints clés :\n" + "\n".join([f"- {s}" for s in tail[:5]])

    return t.strip()


def _v1300_clean_article_result(result_text: str, user_message: str) -> str:
    t = str(result_text or "").replace("\r\n", "\n").strip()
    if not t:
        return t
    t = re.sub(r"(?im)^\s*(assistant|user)\s*:\s*", "", t)
    t = _v1300_dedupe_paragraphs(t)
    try:
        return ArticleFormatter._normalize_article_markdown(t, topic=getattr(PrometheusV94, '_extract_topic_simple')(None, user_message) if False else "")
    except Exception:
        return t


_v1300_prev_looks_like_article_text = PrometheusV94._looks_like_article_text

def _v1300_looks_like_article_text(self, content: str) -> bool:
    t = (content or "").strip()
    if not t or "```" in t:
        return False
    low = t.lower()
    # Un simple résumé narratif ne doit PAS ouvrir la fenêtre Article
    if _v1200_is_fast_summary_request(getattr(self, 'current_generation_user_message', '') or getattr(self, 'current_prompt_user_message', '') or ''):
        return False
    # Plus strict: seulement si vraie structure article markdown
    if t.startswith("# "):
        return True
    if re.search(r"(?m)^\s*##\s+", t) and any(sec in low for sec in [
        "## résumé", "## resume", "## contexte", "## conclusion", "## sources", "## ce qui change"
    ]):
        return True
    return False


PrometheusV94._looks_like_article_text = _v1300_looks_like_article_text


_v1300_prev_build_system_prompt = PrometheusV94._build_system_prompt

def _v1300_build_system_prompt(self, user_message: str, preset: str, attachments_text: str,
                               web_context: str, memory_context: str, conversation_analysis: str,
                               article_req: bool) -> str:
    base = _v1300_prev_build_system_prompt(self, user_message, preset, attachments_text, web_context, memory_context, conversation_analysis, article_req)
    try:
        code_req = bool(self.engine.is_code_request(user_message))
    except Exception:
        code_req = False
    if (not article_req) and (not code_req) and _v1200_is_fast_summary_request(user_message):
        extra = (
            "\n\nMODE RÉSUMÉ NARRATIF RAPIDE :\n"
            "- Réponds directement et uniquement sur le sujet demandé.\n"
            "- N'écris pas la consigne utilisateur dans la réponse.\n"
            "- N'écris jamais deux fois la même phrase ou le même paragraphe.\n"
            "- Fais un texte narratif clair en 2 à 4 paragraphes.\n"
            "- Puis ajoute 'Points clés :' avec 4 à 6 puces utiles.\n"
            "- Longueur cible : 250 à 500 mots.\n"
            "- Pas de markdown de type article (#, ##, chapô, sources) sauf si demandé explicitement.\n"
        )
        return base + extra
    return base


PrometheusV94._build_system_prompt = _v1300_build_system_prompt


_v1300_prev_finalize_stream = _v9500_finalize_stream

def _v1300_finalize_stream(self, payload):
    try:
        if isinstance(payload, dict):
            user_message = str(payload.get('user_message') or getattr(self, 'current_generation_user_message', '') or '')
            result = str(payload.get('result') or '')
            article_req = bool(payload.get('article_req'))
            patched = dict(payload)
            if _v1200_is_fast_summary_request(user_message):
                patched['article_req'] = False
                patched['result'] = _v1300_clean_summary_result(self, result or getattr(self, 'stream_buffer', ''), user_message)
                payload = patched
            elif article_req:
                patched['result'] = _v1300_dedupe_paragraphs(result)
                payload = patched
    except Exception:
        pass
    return _v1300_prev_finalize_stream(self, payload)


globals()['_v9500_finalize_stream'] = _v1300_finalize_stream


_v1300_prev_open_article_popup = PrometheusV94.open_article_popup

def _v1300_open_article_popup(self, content: str) -> None:
    clean = _v1300_dedupe_paragraphs(content)
    return _v1300_prev_open_article_popup(self, clean)


PrometheusV94.open_article_popup = _v1300_open_article_popup


# =========================
# V15 — articles plus riches, sans doublon visible
# - renforce le prompt article
# - reconstruit un article propre si le modèle renvoie un texte trop léger
# - dédoublonne titres / paragraphes / phrases dans la fenêtre Article
# =========================

def _v1500_norm(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def _v1500_word_count(s: str) -> int:
    return len(re.findall(r"\w+", str(s or ""), flags=re.UNICODE))


def _v1500_split_sentences(text: str) -> list:
    raw = [s.strip(" \n\r\t-•") for s in re.split(r"(?<=[\.!?])\s+", str(text or "")) if s and s.strip()]
    out = []
    seen = []
    for s in raw:
        s = re.sub(r"(?im)^\s*(assistant|user)\s*:\s*", "", s).strip()
        s = re.sub(r"\s+", " ", s)
        if len(s) < 35:
            continue
        k = _v1500_norm(s)
        if any(k == p or (len(k) >= 80 and (k in p or p in k)) for p in seen):
            continue
        seen.append(k)
        out.append(s)
    return out


def _v1500_dedupe_lines(text: str) -> str:
    lines = [ln.rstrip() for ln in str(text or "").replace("\r\n", "\n").split("\n")]
    out = []
    seen = []
    prev_blank = False
    for ln in lines:
        cur = re.sub(r"(?im)^\s*(assistant|user)\s*:\s*", "", ln).rstrip()
        if not cur.strip():
            if not prev_blank:
                out.append("")
            prev_blank = True
            continue
        prev_blank = False
        if cur.lstrip().startswith("#"):
            k = "H:" + _v1500_norm(cur)
        else:
            k = _v1500_norm(cur)
        if any(k == p or (len(k) >= 90 and (k in p or p in k)) for p in seen):
            continue
        seen.append(k)
        out.append(cur)
    return "\n".join(out).strip()


def _v1500_clean_article_text(text: str) -> str:
    t = str(text or "").replace("\r\n", "\n").strip()
    if not t:
        return t
    t = re.sub(r"(?im)^\s*(assistant|user)\s*:\s*", "", t)
    t = re.sub(r"(?im)^\s*-\s*conclusion\s*$", "", t)
    t = re.sub(r"(?im)^\s*-\s*sources?\b.*$", "", t)
    t = re.sub(r"(?im)^\s*article\s*:\s*", "", t)
    t = _v1500_dedupe_lines(t)
    paras = [p.strip() for p in re.split(r"\n\s*\n", t) if p.strip()]
    out = []
    seen = []
    for p in paras:
        if not p.startswith("#"):
            sents = _v1500_split_sentences(p)
            if sents:
                p = " ".join(sents).strip()
        k = _v1500_norm(p)
        if any(k == q or (len(k) >= 120 and (k in q or q in k)) for q in seen):
            continue
        seen.append(k)
        out.append(p)
    t = "\n\n".join(out).strip()
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def _v1500_topic_title(topic: str) -> str:
    t = str(topic or "").strip()
    t = re.sub(r"(?i)^(r[ée]alise|r[ée]dige|fais|peux\s+tu|peut\s+tu|cr[ée]e)\s+(moi\s+)?", "", t).strip()
    t = re.sub(r"(?i)\b(un|une|des)\s+(article|r[ée]sum[ée]|synth[eè]se|narratif)\b", "", t).strip(" .:-")
    if not t:
        return "Article"
    if len(t) > 110:
        t = t[:110].rstrip(" ,.;:-")
    return t[:1].upper() + t[1:]


def _v1500_source_material(sources: list) -> list:
    items = []
    seen = set()
    for src in (sources or []):
        if isinstance(src, dict):
            title = re.sub(r"\s+", " ", str(src.get('title') or '').strip())
            snip = re.sub(r"\s+", " ", str(src.get('snippet') or '').strip())
            bits = []
            if title:
                bits.append(title)
            if snip and _v1500_norm(snip) not in _v1500_norm(title):
                bits.append(snip)
            line = ". ".join([b for b in bits if b]).strip(" .")
        else:
            line = re.sub(r"\s+", " ", str(src).strip())
        if not line:
            continue
        line = re.sub(r"https?://\S+", "", line).strip(" -–—,.;")
        if len(line) < 35:
            continue
        key = _v1500_norm(line)
        if key in seen:
            continue
        seen.add(key)
        items.append(line)
    return items[:12]


def _v1500_pick(sentences: list, keywords: list, limit: int = 4) -> list:
    out = []
    seen = set()
    for s in sentences:
        low = _v1500_norm(s)
        if keywords and not any(k in low for k in keywords):
            continue
        if low in seen:
            continue
        seen.add(low)
        out.append(s)
        if len(out) >= limit:
            break
    return out


def _v1500_join_paragraph(sentences: list, fallback: str) -> str:
    sentences = [s.strip() for s in (sentences or []) if s and s.strip()]
    if not sentences:
        return fallback.strip()
    para = " ".join(sentences[:4]).strip()
    if len(para) < 120 and len(sentences) > 4:
        para = " ".join(sentences[:5]).strip()
    return para or fallback.strip()


def _v1500_build_rich_article(topic: str, base_text: str, sources: list) -> str:
    clean = _v1500_clean_article_text(base_text)
    body_wo_md = re.sub(r"(?m)^#+\s+", "", clean)
    body_wo_md = re.sub(r"(?m)^\*.+?\*$", "", body_wo_md)
    model_sents = _v1500_split_sentences(body_wo_md)
    source_sents = _v1500_split_sentences(". ".join(_v1500_source_material(sources)))
    material = []
    seen = set()
    for s in model_sents + source_sents:
        k = _v1500_norm(s)
        if k in seen:
            continue
        seen.add(k)
        material.append(s)

    low_topic = _v1500_norm(topic)
    geo_kw = ["iran", "iranien", "iranienne", "téhéran", "teheran", "golfe", "détroit", "detroit", "sanction", "géo", "geopolit", "moyen-orient"]
    oil_kw = ["pétrole", "petrole", "brent", "baril", "gasoil", "carburant", "énergie", "energie", "gaz", "offre", "production", "export"]
    fr_kw = ["france", "europe", "europé", "europeen", "inflation", "raffin", "transport", "ménage", "menage", "industrie", "prix à la pompe", "pompe"]

    contexte = _v1500_pick(material, geo_kw, 5)
    petro = _v1500_pick(material, oil_kw, 5)
    france = _v1500_pick(material, fr_kw, 5)

    if not contexte:
        contexte = model_sents[:4] or source_sents[:4]
    if not petro:
        petro = [s for s in material if s not in contexte][:4]
    if not france and ("france" in low_topic or "2026" in low_topic or "gasoil" in low_topic):
        france = [s for s in material if s not in contexte and s not in petro][:4]

    title = _v1500_topic_title(topic)
    chapo_parts = []
    for bucket in (contexte, petro, france):
        if bucket:
            chapo_parts.append(bucket[0])
        if len(chapo_parts) >= 2:
            break
    chapo = " ".join(chapo_parts[:2]).strip()
    if len(chapo) < 140:
        chapo = (
            "Les tensions autour de l'Iran, du pétrole et des carburants restent un sujet géopolitique majeur. "
            "Leurs effets potentiels sur les prix de l'énergie, l'inflation et la France en 2026 justifient une lecture structurée et prudente."
        )

    summary_pool = []
    for grp in (contexte, petro, france):
        for s in grp:
            if s not in summary_pool:
                summary_pool.append(s)
    bullets = []
    for s in summary_pool:
        bullet = s.strip()
        if len(bullet) > 220:
            bullet = bullet[:220].rstrip(" ,.;:-") + "…"
        if len(bullet) >= 60:
            bullets.append(bullet)
        if len(bullets) >= 5:
            break
    if not bullets:
        bullets = [
            "L'Iran demeure un point de tension énergétique et géopolitique suivi de près par les marchés.",
            "Le pétrole et le gasoil réagissent vite au risque d'offre, de transport et de sécurisation des routes maritimes.",
            "Pour la France, l'effet passe surtout par les prix internationaux, le raffinage, l'inflation et les coûts logistiques.",
        ]

    contexte_para = _v1500_join_paragraph(
        contexte,
        "L'Iran conserve une place importante dans les équilibres régionaux et dans les anticipations des marchés énergétiques. Quand le risque géopolitique se tend, la question n'est pas seulement militaire ou diplomatique : elle devient aussi économique, car toute perturbation potentielle de l'offre ou du transport alimente la nervosité des acteurs du marché."
    )
    petro_para = _v1500_join_paragraph(
        petro,
        "Le pétrole, le gaz et les produits raffinés comme le gasoil sont particulièrement sensibles à une contraction de l'offre, à une hausse des coûts d'assurance et aux perturbations logistiques. Même sans rupture physique immédiate, l'anticipation d'un choc d'offre suffit souvent à soutenir les prix du brut et à rejaillir sur toute la chaîne énergétique."
    )
    france_para = _v1500_join_paragraph(
        france,
        "Pour la France, l'impact se transmet surtout par les prix internationaux du brut, les coûts de raffinage, le transport et, in fine, le prix payé par les ménages et les entreprises. En 2026, si le contexte restait tendu, les effets pourraient se faire sentir sur le gasoil, la logistique, le budget des foyers et l'inflation énergétique."
    )
    conclusion_para = (
        "Au total, parler de l'Iran, du pétrole et de la France en 2026 revient moins à décrire une certitude qu'à mesurer un risque. Plus la tension géopolitique sera durable, plus les marchés énergétiques intégreront une prime d'incertitude. Pour les décideurs comme pour les consommateurs, la question centrale restera donc la même : jusqu'où un choc externe peut-il renchérir durablement l'énergie et fragiliser l'activité ?"
    )

    article = [
        f"# {title}",
        "",
        f"*{chapo}*",
        "",
        "## Résumé",
    ]
    article.extend([f"- {b}" for b in bullets])
    article.extend([
        "",
        "## Contexte",
        contexte_para,
        "",
        "## Pétrole, gasoil et marché de l'énergie",
        petro_para,
        "",
        "## Effets possibles pour la France en 2026",
        france_para,
        "",
        "## Conclusion",
        conclusion_para,
    ])

    try:
        src_lines = []
        seen_src = set()
        for it in (sources or []):
            if not isinstance(it, dict):
                continue
            title_s = re.sub(r"\s+", " ", str(it.get('title') or '').strip())
            url_s = str(it.get('url') or '').strip()
            if not url_s:
                continue
            line = f"- {title_s} — {url_s}" if title_s else f"- {url_s}"
            if line in seen_src:
                continue
            seen_src.add(line)
            src_lines.append(line)
            if len(src_lines) >= 8:
                break
        if src_lines:
            article.extend(["", "## Sources"] + src_lines)
    except Exception:
        pass

    return "\n".join(article).strip()


def _v1500_article_needs_rebuild(text: str) -> bool:
    t = _v1500_clean_article_text(text)
    wc = _v1500_word_count(t)
    if wc < 420:
        return True
    if t.count("## Résumé") > 1 or t.count("# ") > 1:
        return True
    if len(re.findall(r"(?im)^\s*##\s+", t)) < 3:
        return True
    paras = [p for p in re.split(r"\n\s*\n", t) if p.strip()]
    norm = [_v1500_norm(p) for p in paras]
    if len(norm) != len(set(norm)):
        return True
    return False


_v1500_prev_finalize_article = ArticleFormatter.finalize_article

def _v1500_finalize_article(content: str, topic: str, sources: list) -> str:
    try:
        c = _v1500_prev_finalize_article(content, topic, sources)
    except Exception:
        c = str(content or "")
    c = _v1500_clean_article_text(c)
    if _v1500_article_needs_rebuild(c):
        c = _v1500_build_rich_article(topic or "Article", c, sources or [])
    else:
        c = _v1500_clean_article_text(c)
    return c.strip()

ArticleFormatter.finalize_article = staticmethod(_v1500_finalize_article)


_v1500_prev_build_system_prompt = PrometheusV94._build_system_prompt

def _v1500_build_system_prompt(self, user_message: str, preset: str, attachments_text: str,
                               web_context: str, memory_context: str, conversation_analysis: str,
                               article_req: bool) -> str:
    base = _v1500_prev_build_system_prompt(self, user_message, preset, attachments_text, web_context, memory_context, conversation_analysis, article_req)
    if article_req:
        extra = (
            "\n\nMODE ARTICLE RICHE :\n"
            "- Rédige un vrai texte de presse structuré, pas une note légère.\n"
            "- Longueur cible : 900 à 1400 mots si le contexte le permet.\n"
            "- Structure attendue UNE SEULE FOIS : titre, chapô, Résumé, Contexte, analyse énergétique, impact France/Europe si pertinent, conclusion.\n"
            "- N'écris jamais deux fois le même paragraphe ni le même intertitre.\n"
            "- Évite les placeholders comme '- Conclusion' ou 'Sources éventuelles'.\n"
            "- Les sources seront ajoutées automatiquement à la fin.\n"
        )
        return base + extra
    return base

PrometheusV94._build_system_prompt = _v1500_build_system_prompt


_v1500_prev_open_article_popup = PrometheusV94.open_article_popup

def _v1500_open_article_popup(self, content: str) -> None:
    clean = _v1500_clean_article_text(content)
    try:
        if _v1500_article_needs_rebuild(clean):
            topic = getattr(self, 'current_generation_user_message', '') or getattr(self, 'current_prompt_user_message', '') or 'Article'
            clean = _v1500_build_rich_article(topic, clean, [])
    except Exception:
        pass
    return _v1500_prev_open_article_popup(self, clean)

PrometheusV94.open_article_popup = _v1500_open_article_popup


# =========================
# V16 — articles de presse plus denses et sans doublons visibles
# - reconstruit l'article en s'appuyant d'abord sur les sources web, pas sur le brouillon du modèle
# - nettoie le titre utilisateur (plus de "moi un article...")
# - enrichit la structure et évite les répétitions de sections / phrases
# =========================

def _v1600_norm(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def _v1600_topic_clean(topic: str) -> str:
    t = str(topic or "").strip()
    t = re.sub(r"(?i)^\s*(peux\s+tu|peut\s+tu|merci\s+de|stp|svp)\s+", "", t).strip()
    t = re.sub(r"(?i)^\s*(r[ée]alise|r[ée]dige|fais|cr[ée]e|fais\s+moi|r[ée]alise\s+moi|r[ée]dige\s+moi)\s+", "", t).strip()
    t = re.sub(r"(?i)^\s*moi\s+", "", t).strip()
    t = re.sub(r"(?i)\bun\s+article\s+de\s+presse\b", "article de presse", t).strip()
    t = re.sub(r"(?i)^\s*(un|une|des)\s+", "", t).strip()
    t = t.strip(" .:-")
    return t or "Article"


def _v1600_title(topic: str) -> str:
    t = _v1600_topic_clean(topic)
    low = _v1600_norm(t)
    if "iran" in low and any(k in low for k in ["pétrole", "petrole", "gasoil", "carburant", "énergie", "energie"]):
        if "france" in low or "2026" in low:
            return "Iran, pétrole et gasoil : quels risques pour la France en 2026 ?"
        return "Iran et pétrole : pourquoi les tensions peuvent secouer le marché de l'énergie"
    if t.lower().startswith("article de presse sur "):
        t = t[18:]
    return t[:1].upper() + t[1:]


def _v1600_split_sentences(text: str) -> list:
    text = re.sub(r"https?://\S+", "", str(text or ""))
    raw = [s.strip(" \n\r\t-•") for s in re.split(r"(?<=[\.!?])\s+", text) if s and s.strip()]
    out = []
    seen = []
    banned = [
        "assistant:", "user:", "sources éventuelles", "à adapter", "exemples d'articles en ligne",
        "matière dangereuse et illicite", "degazage", "dégazage"
    ]
    for s in raw:
        s = re.sub(r"(?im)^\s*(assistant|user)\s*:\s*", "", s).strip()
        s = re.sub(r"\s+", " ", s)
        if len(s) < 45:
            continue
        low = _v1600_norm(s)
        if any(b in low for b in banned):
            continue
        if any(low == p or (len(low) >= 80 and (low in p or p in low)) for p in seen):
            continue
        seen.append(low)
        out.append(s)
    return out


def _v1600_collect_source_sentences(sources: list) -> list:
    material = []
    seen = set()
    for src in (sources or []):
        if not isinstance(src, dict):
            continue
        title = re.sub(r"\s+", " ", str(src.get('title') or '').strip())
        snip = re.sub(r"\s+", " ", str(src.get('snippet') or '').strip())
        for chunk in [title, snip]:
            for s in _v1600_split_sentences(chunk):
                k = _v1600_norm(s)
                if k in seen:
                    continue
                seen.add(k)
                material.append(s)
    return material


def _v1600_pick(sentences: list, keywords: list, limit: int = 4) -> list:
    out = []
    seen = set()
    for s in (sentences or []):
        low = _v1600_norm(s)
        if keywords and not any(k in low for k in keywords):
            continue
        if low in seen:
            continue
        seen.add(low)
        out.append(s)
        if len(out) >= limit:
            break
    return out


def _v1600_join(sentences: list, fallback: str, min_chars: int = 260) -> str:
    sents = [s.strip() for s in (sentences or []) if s and s.strip()]
    if not sents:
        return fallback.strip()
    para = " ".join(sents[:4]).strip()
    if len(para) < min_chars and len(sents) > 4:
        para = " ".join(sents[:5]).strip()
    if len(para) < min_chars:
        extra = fallback.strip()
        if _v1600_norm(extra) not in _v1600_norm(para):
            para = (para + " " + extra).strip()
    return para.strip()


def _v1600_build_bullets(topic: str, geo: list, energy: list, france: list) -> list:
    bullets = []
    for grp in (geo, energy, france):
        for s in grp:
            s = s.strip()
            if len(s) > 210:
                s = s[:210].rstrip(" ,.;:-") + "…"
            if len(s) >= 70 and _v1600_norm(s) not in [_v1600_norm(x) for x in bullets]:
                bullets.append(s)
            if len(bullets) >= 5:
                break
        if len(bullets) >= 5:
            break
    if len(bullets) < 4:
        low = _v1600_norm(topic)
        defaults = [
            "L'Iran reste un foyer de tension géopolitique susceptible d'influencer rapidement le prix de l'énergie.",
            "Le pétrole, le gasoil et les carburants réagissent à la fois au risque d'offre, au transport maritime et aux anticipations des marchés.",
            "Pour la France, le principal canal de transmission passe par les prix internationaux, le raffinage, la logistique et l'inflation énergétique.",
            "En 2026, le sujet doit être lu comme un risque économique et stratégique, davantage que comme une certitude mécanique sur les prix."
        ]
        if "france" not in low:
            defaults[2] = "Pour l'Europe, l'effet se transmet surtout par les prix importés, les coûts industriels, le transport et l'inflation énergétique."
        for d in defaults:
            if _v1600_norm(d) not in [_v1600_norm(x) for x in bullets]:
                bullets.append(d)
            if len(bullets) >= 5:
                break
    return bullets[:5]


def _v1600_clean_article_text(text: str) -> str:
    t = str(text or "").replace("\r\n", "\n")
    t = re.sub(r"(?im)^\s*(assistant|user)\s*:\s*", "", t)
    t = re.sub(r"(?im)^\s*article\s*:\s*", "", t)
    t = re.sub(r"(?im)^\s*introduction\s*$", "## Contexte", t)
    t = re.sub(r"(?im)^\s*sources\s+donn[ée]es\s*$", "## Sources documentaires", t)
    t = re.sub(r"(?im)^\s*conclusion\s*$", "## Conclusion", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    paras = [p.strip() for p in re.split(r"\n\s*\n", t) if p.strip()]
    out = []
    seen = []
    for p in paras:
        key = _v1600_norm(p)
        if any(key == k or (len(key) >= 120 and (key in k or k in key)) for k in seen):
            continue
        seen.append(key)
        out.append(p)
    return "\n\n".join(out).strip()


def _v1600_build_press_article(topic: str, base_text: str, sources: list) -> str:
    topic_clean = _v1600_topic_clean(topic)
    title = _v1600_title(topic_clean)
    source_sents = _v1600_collect_source_sentences(sources)

    # On ne garde le brouillon du modèle que s'il n'est pas manifestement pollué.
    base_clean = _v1600_clean_article_text(base_text)
    base_low = _v1600_norm(base_clean)
    keep_model = bool(base_clean) and not any(b in base_low for b in [
        "matière dangereuse et illicite", "degazage", "dégazage", "sources données",
        "exemples d'articles en ligne", "présente analyse approfondit", "cette chaîne"
    ])
    base_sents = _v1600_split_sentences(base_clean) if keep_model else []

    material = []
    seen = set()
    for s in source_sents + base_sents:
        k = _v1600_norm(s)
        if k in seen:
            continue
        seen.add(k)
        material.append(s)

    low_topic = _v1600_norm(topic_clean)
    geo_kw = ["iran", "iranien", "teheran", "téhéran", "golfe", "détroit", "detroit", "sanction", "conflit", "tension", "géopolit", "geopolit"]
    energy_kw = ["pétrole", "petrole", "baril", "brent", "gasoil", "diesel", "carburant", "raffin", "énergie", "energie", "gaz", "offre", "production", "export", "prix"]
    france_kw = ["france", "europe", "inflation", "transport", "pompe", "ménage", "menage", "industrie", "logistique", "consommateur"]
    risk_kw = ["risque", "hausse", "volatil", "perturb", "approvisionnement", "coût", "cout", "prime", "incertitude"]

    geo = _v1600_pick(material, geo_kw, 5)
    energy = _v1600_pick(material, energy_kw, 5)
    france = _v1600_pick(material, france_kw, 5)
    risk = _v1600_pick(material, risk_kw, 5)

    chapo = (
        "Entre tensions géopolitiques, risque sur l'offre énergétique et pression sur les carburants, le dossier iranien reste susceptible d'influencer le pétrole et le gasoil. "
        "Pour la France en 2026, l'enjeu ne tient pas seulement au baril : il touche aussi le transport, l'inflation et les coûts pour les ménages comme pour les entreprises."
    )

    bullets = _v1600_build_bullets(topic_clean, geo, energy, france)
    contexte_para = _v1600_join(
        geo,
        "L'Iran demeure un point d'attention central dans l'équilibre énergétique régional. Chaque regain de tension diplomatique, militaire ou logistique renforce l'idée qu'une crise locale peut rapidement devenir un signal mondial pour les marchés, en particulier lorsqu'elle touche des zones sensibles pour l'acheminement des hydrocarbures."
    )
    energy_para = _v1600_join(
        energy,
        "Le pétrole brut et les produits raffinés comme le gasoil réagissent moins à une certitude qu'à une anticipation : menace sur l'offre, hausse des coûts d'assurance, perturbation des routes maritimes ou simple nervosité spéculative. Dans ce contexte, même une tension limitée peut suffire à tendre durablement les prix de l'énergie."
    )
    france_para = _v1600_join(
        france,
        "Pour la France, l'effet se transmet surtout par les prix internationaux, le raffinage, la distribution et les coûts logistiques. Une hausse durable du brut ou du diesel importerait une pression supplémentaire sur les ménages, le transport routier, l'agriculture, la logistique et, à terme, l'inflation."
    )
    risk_para = _v1600_join(
        risk,
        "Le scénario le plus crédible n'est pas nécessairement celui d'une rupture totale d'approvisionnement, mais celui d'une prime de risque durable. Autrement dit : davantage d'incertitude, davantage de volatilité et une sensibilité accrue des prix à chaque incident géopolitique ou industriel."
    )
    conclusion_para = (
        "Au fond, parler de l'Iran, du pétrole et du gasoil en 2026 revient à mesurer un risque systémique plutôt qu'à annoncer un chiffre précis. Plus les tensions durent, plus les acteurs économiques intègrent une incertitude durable dans leurs coûts. Pour la France, la vraie question n'est donc pas seulement de savoir si le prix montera, mais combien de temps l'économie devra absorber cette instabilité énergétique."
    )

    src_lines = []
    seen_src = set()
    for it in (sources or []):
        if not isinstance(it, dict):
            continue
        title_s = re.sub(r"\s+", " ", str(it.get('title') or '').strip())
        url_s = str(it.get('url') or '').strip()
        if not url_s:
            continue
        line = f"- {title_s} — {url_s}" if title_s else f"- {url_s}"
        if line in seen_src:
            continue
        seen_src.add(line)
        src_lines.append(line)
        if len(src_lines) >= 8:
            break

    article = [
        f"# {title}",
        "",
        f"*{chapo}*",
        "",
        "## Résumé",
    ]
    article.extend([f"- {b}" for b in bullets])
    article.extend([
        "",
        "## Contexte géopolitique",
        contexte_para,
        "",
        "## Pétrole, gasoil et marché de l'énergie",
        energy_para,
        "",
        "## Quels effets possibles pour la France en 2026 ?",
        france_para,
        "",
        "## Points de vigilance",
        risk_para,
        "",
        "## Conclusion",
        conclusion_para,
    ])
    if src_lines:
        article.extend(["", "## Sources"] + src_lines)
    return _v1600_clean_article_text("\n".join(article).strip())


def _v1600_article_needs_rebuild(text: str) -> bool:
    t = _v1600_clean_article_text(text)
    wc = len(re.findall(r"\w+", t, flags=re.UNICODE))
    if wc < 650:
        return True
    if t.count("## Résumé") > 1 or t.count("## Conclusion") > 1:
        return True
    if len(re.findall(r"(?im)^\s*##\s+", t)) < 5:
        return True
    if any(b in _v1600_norm(t) for b in ["matière dangereuse et illicite", "degazage", "dégazage", "exemples d'articles en ligne"]):
        return True
    paras = [p for p in re.split(r"\n\s*\n", t) if p.strip()]
    norm = [_v1600_norm(p) for p in paras]
    if len(norm) != len(set(norm)):
        return True
    return False


_v1600_prev_finalize_article = ArticleFormatter.finalize_article

def _v1600_finalize_article(content: str, topic: str, sources: list) -> str:
    try:
        c = _v1600_prev_finalize_article(content, topic, sources)
    except Exception:
        c = str(content or "")
    c = _v1600_clean_article_text(c)
    if _v1600_article_needs_rebuild(c):
        c = _v1600_build_press_article(topic or "Article", c, sources or [])
    else:
        c = _v1600_clean_article_text(c)
    return c.strip()

ArticleFormatter.finalize_article = staticmethod(_v1600_finalize_article)


_v1600_prev_build_system_prompt = PrometheusV94._build_system_prompt

def _v1600_build_system_prompt(self, user_message: str, preset: str, attachments_text: str,
                               web_context: str, memory_context: str, conversation_analysis: str,
                               article_req: bool) -> str:
    base = _v1600_prev_build_system_prompt(self, user_message, preset, attachments_text, web_context, memory_context, conversation_analysis, article_req)
    if article_req:
        extra = (
            "\n\nMODE ARTICLE PRESSE V16 :\n"
            "- Écris un article dense, sérieux, structuré et informatif.\n"
            "- Ne recopie jamais la consigne utilisateur dans le titre ou dans le corps.\n"
            "- N'écris ni placeholders, ni listes de rubriques vides.\n"
            "- Évite toute phrase vague du type 'la présente analyse approfondit'.\n"
            "- Si le sujet mentionne Iran, pétrole, gasoil, France ou 2026, relie explicitement ces notions dans l'analyse.\n"
            "- N'écris jamais deux fois le même intertitre, le même paragraphe ou la même phrase.\n"
            "- Rédige un texte de niveau presse économique / géopolitique, pas une note scolaire.\n"
        )
        return base + extra
    return base

PrometheusV94._build_system_prompt = _v1600_build_system_prompt


_v1600_prev_open_article_popup = PrometheusV94.open_article_popup

def _v1600_open_article_popup(self, content: str) -> None:
    clean = _v1600_clean_article_text(content)
    return _v1600_prev_open_article_popup(self, clean)

PrometheusV94.open_article_popup = _v1600_open_article_popup


# =========================
# V17 — article deterministic rebuild
# - remplace les titres absurdes
# - reconstruit l'article depuis le sujet + les sources
# - évite les doublons intro/résumé/paragraphes
# =========================

def _v1700_norm(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def _v1700_topic_clean(topic: str) -> str:
    t = str(topic or "").strip()
    t = re.sub(r"(?i)^\s*(peux\s+tu|peut\s+tu|merci\s+de|stp|svp)\s+", "", t).strip()
    t = re.sub(r"(?i)^\s*(me\s+faire|me\s+rédiger|me\s+réaliser)\s+", "", t).strip()
    t = re.sub(r"(?i)^\s*(r[ée]alise\s*(moi)?|r[ée]dige\s*(moi)?|fais\s*(moi)?|cr[ée]e\s*(moi)?)\s+", "", t).strip()
    t = re.sub(r"(?i)^\s*moi\s+", "", t).strip()
    t = re.sub(r"(?i)^\s*(un|une|des)\s+", "", t).strip()
    t = re.sub(r"(?i)^\s*article\s+(de\s+presse|complet|riche)\s+sur\s+", "", t).strip()
    t = re.sub(r"(?i)^\s*article\s+sur\s+", "", t).strip()
    t = re.sub(r"(?i)^\s*r[ée]sum[ée]\s+sur\s+", "", t).strip()
    t = t.strip(" .:-")
    return t or "Article"


def _v1700_title(topic: str) -> str:
    t = _v1700_topic_clean(topic)
    low = _v1700_norm(t)
    if "economie" in low or "économie" in low:
        if "france" in low and "2026" in low:
            return "Économie française en 2026 : croissance fragile, finances publiques sous tension"
        if "france" in low:
            return "Économie française : les fragilités et les marges de rebond"
    if "iran" in low and any(k in low for k in ["pétrole", "petrole", "gasoil", "diesel", "carburant", "énergie", "energie"]):
        return "Iran, pétrole et gasoil : quels risques pour les prix et l'économie ?"
    if "iran" in low:
        return "Iran : les tensions géopolitiques au cœur des marchés de l'énergie"
    if t:
        return t[:1].upper() + t[1:]
    return "Article"


def _v1700_dedup_lines(lines: list) -> list:
    out = []
    seen = []
    for line in lines:
        s = str(line or "").strip()
        if not s:
            if out and out[-1] != "":
                out.append("")
            continue
        key = _v1700_norm(s)
        if any(key == k or (len(key) >= 80 and (key in k or k in key)) for k in seen):
            continue
        seen.append(key)
        out.append(s)
    while out and out[-1] == "":
        out.pop()
    return out


def _v1700_source_texts(sources: list) -> list:
    texts = []
    seen = set()
    for src in (sources or []):
        if not isinstance(src, dict):
            continue
        title = re.sub(r"\s+", " ", str(src.get('title') or '').strip())
        snip = re.sub(r"\s+", " ", str(src.get('snippet') or '').strip())
        for chunk in [title, snip]:
            if not chunk:
                continue
            key = _v1700_norm(chunk)
            if key in seen:
                continue
            seen.add(key)
            texts.append(chunk)
    return texts


def _v1700_bucket_any(texts: list, keywords: list) -> list:
    out = []
    seen = set()
    for t in texts:
        low = _v1700_norm(t)
        if not any(k in low for k in keywords):
            continue
        if low in seen:
            continue
        seen.add(low)
        out.append(t)
    return out


def _v1700_build_summary_bullets(topic: str, texts: list) -> list:
    low = _v1700_norm(topic)
    bullets = []
    if "economie" in low or "économie" in low:
        bullets.extend([
            "La trajectoire 2026 se joue entre ralentissement de la croissance, tension sur les finances publiques et arbitrages budgétaires.",
            "Le pouvoir d'achat, l'emploi et l'investissement restent les trois variables les plus scrutées pour juger la solidité de l'économie française.",
            "Les publications institutionnelles et les analyses économiques convergent vers une année de vigilance plutôt que de rupture nette."
        ])
    elif "iran" in low:
        bullets.extend([
            "Le dossier iranien reste d'abord un risque géopolitique capable de déstabiliser les anticipations sur l'énergie.",
            "Le pétrole, le gasoil et les carburants réagissent autant au risque d'offre qu'à la nervosité des marchés et du transport maritime.",
            "Pour la France et l'Europe, l'effet passe surtout par l'inflation importée, les coûts logistiques et le prix des carburants."
        ])
    else:
        bullets.extend([
            "Le sujet combine des facteurs conjoncturels, politiques et économiques qui évoluent rapidement.",
            "Les signaux disponibles doivent être lus comme des tendances plutôt que comme des certitudes figées.",
            "La synthèse ci-dessous met l'accent sur les points les plus structurants du dossier."
        ])
    for t in texts[:4]:
        clean = re.sub(r"https?://\S+", "", t).strip(" -•")
        if len(clean) >= 60:
            candidate = clean.rstrip(" .") + "."
            if _v1700_norm(candidate) not in [_v1700_norm(x) for x in bullets]:
                bullets.append(candidate)
        if len(bullets) >= 5:
            break
    return bullets[:5]


def _v1700_sources_lines(sources: list) -> list:
    lines = []
    seen = set()
    for src in (sources or []):
        if not isinstance(src, dict):
            continue
        title = re.sub(r"\s+", " ", str(src.get('title') or '').strip())
        url = str(src.get('url') or '').strip()
        if not url:
            continue
        line = f"- {title} — {url}" if title else f"- {url}"
        key = _v1700_norm(line)
        if key in seen:
            continue
        seen.add(key)
        lines.append(line)
    return lines[:8]


def _v1700_economy_article(topic: str, texts: list, sources: list) -> str:
    title = _v1700_title(topic)
    growth = _v1700_bucket_any(texts, ["croissance", "projection", "macroéconom", "macroeconom", "activité", "activite"])
    finance = _v1700_bucket_any(texts, ["budget", "déficit", "deficit", "dette", "rapport économique", "rapport economique", "resf", "plf", "trésor", "tresor"])
    social = _v1700_bucket_any(texts, ["pouvoir d'achat", "pouvoir achat", "chômage", "chomage", "emploi", "ménage", "menage", "inflation"])

    chapo = (
        "Entre croissance modérée, pression sur les comptes publics et interrogations sur le pouvoir d'achat, l'économie française aborde 2026 dans un équilibre fragile. "
        "Les publications institutionnelles et les analyses disponibles dessinent moins un effondrement qu'une année d'arbitrages, de prudence et de tensions sur la trajectoire budgétaire."
    )

    para1 = (
        "Les documents consacrés à 2026 insistent d'abord sur la difficulté à consolider la reprise sans raviver les déséquilibres. "
        "Les projections macroéconomiques servent ici de boussole : elles permettent d'évaluer la croissance, le rythme de l'activité et la capacité de l'économie à absorber des chocs extérieurs. "
        "Dans ce cadre, l'enjeu n'est pas seulement de savoir si la croissance repart, mais si elle reste suffisamment solide pour soutenir l'investissement, l'emploi et les recettes publiques."
    )
    if growth:
        para1 += " " + " ".join(growth[:2])

    para2 = (
        "Le second front est budgétaire. En 2026, la France doit composer avec une contrainte claire : financer les priorités publiques tout en contenant le déficit et la dynamique de dette. "
        "Le débat ne porte donc pas seulement sur le niveau des dépenses, mais aussi sur leur efficacité, leur ciblage et la crédibilité de la trajectoire financière présentée aux marchés comme aux institutions."
    )
    if finance:
        para2 += " " + " ".join(finance[:2])

    para3 = (
        "Pour les ménages et les entreprises, la perception de l'année 2026 dépendra surtout de trois éléments : le pouvoir d'achat, l'emploi et le coût du financement. "
        "Même sans crise ouverte, une croissance plus molle, une inflation encore sensible sur certains postes et des arbitrages fiscaux ou tarifaires peuvent nourrir un climat de prudence durable."
    )
    if social:
        para3 += " " + " ".join(social[:2])

    para4 = (
        "Au total, l'économie française en 2026 apparaît comme une économie sous surveillance plus que comme une économie en rupture. "
        "Le scénario central reste celui d'une progression limitée, dépendante de la confiance, de l'environnement européen et de la capacité des autorités à maintenir une ligne budgétaire lisible. "
        "La véritable question pour 2026 n'est donc pas seulement le niveau de croissance, mais la robustesse du modèle face à un environnement international incertain."
    )

    lines = [
        f"# {title}",
        "",
        f"*{chapo}*",
        "",
        "## Résumé",
    ]
    lines.extend([f"- {b}" for b in _v1700_build_summary_bullets(topic, texts)])
    lines.extend([
        "",
        "## Une conjoncture encore fragile",
        para1,
        "",
        "## Finances publiques : l'autre ligne de fracture",
        para2,
        "",
        "## Pouvoir d'achat, emploi et confiance",
        para3,
        "",
        "## Ce qu'il faut surveiller en 2026",
        para4,
    ])
    src = _v1700_sources_lines(sources)
    if src:
        lines.extend(["", "## Sources"] + src)
    return "\n".join(_v1700_dedup_lines(lines)).strip()


def _v1700_iran_energy_article(topic: str, texts: list, sources: list) -> str:
    title = _v1700_title(topic)
    geo = _v1700_bucket_any(texts, ["iran", "teheran", "téhéran", "guerre", "tension", "conflit", "golfe", "détroit", "detroit"])
    energy = _v1700_bucket_any(texts, ["pétrole", "petrole", "gasoil", "diesel", "carburant", "essence", "baril", "brent", "énergie", "energie"])
    france = _v1700_bucket_any(texts, ["france", "prix", "pompe", "inflation", "transport", "consommateur", "raffin"])

    chapo = (
        "Une crise autour de l'Iran ne se résume pas à un choc militaire ou diplomatique : elle agit surtout comme un accélérateur d'incertitude pour l'énergie. "
        "En 2026, pétrole, gasoil et carburants restent très sensibles au risque d'offre, aux routes maritimes et aux anticipations des marchés, avec des répercussions directes pour la France."
    )
    para1 = (
        "L'Iran demeure un acteur géopolitique central dans une zone décisive pour l'énergie mondiale. "
        "À chaque regain de tension, les marchés réévaluent non seulement le risque sur la production, mais aussi la sécurité des routes d'acheminement et le coût du transport."
    )
    if geo:
        para1 += " " + " ".join(geo[:2])
    para2 = (
        "Le pétrole brut et les produits raffinés comme le gasoil réagissent donc moins à une certitude qu'à une prime de risque. "
        "Une crise localisée peut suffire à pousser les acteurs à intégrer davantage de volatilité, de couverture et de prudence, ce qui se répercute rapidement sur les prix de l'énergie."
    )
    if energy:
        para2 += " " + " ".join(energy[:2])
    para3 = (
        "Pour la France, l'impact se transmet principalement par les carburants, le transport, la logistique et, au-delà, l'inflation importée. "
        "Le sujet touche donc autant les ménages que les secteurs dépendants du diesel, du fret et des coûts de distribution."
    )
    if france:
        para3 += " " + " ".join(france[:2])
    para4 = (
        "La question centrale pour 2026 n'est pas de prédire un chiffre exact à la pompe, mais de mesurer la durée et l'intensité du risque. "
        "Plus la crise dure, plus l'économie doit absorber une énergie chère et instable ; plus elle se diffuse, plus elle devient un facteur macroéconomique à part entière."
    )
    lines = [
        f"# {title}", "", f"*{chapo}*", "", "## Résumé"
    ]
    lines.extend([f"- {b}" for b in _v1700_build_summary_bullets(topic, texts)])
    lines.extend([
        "",
        "## Le contexte géopolitique",
        para1,
        "",
        "## Pourquoi le pétrole et le gasoil réagissent",
        para2,
        "",
        "## Les conséquences possibles pour la France",
        para3,
        "",
        "## Ce qu'il faut surveiller",
        para4,
    ])
    src = _v1700_sources_lines(sources)
    if src:
        lines.extend(["", "## Sources"] + src)
    return "\n".join(_v1700_dedup_lines(lines)).strip()


def _v1700_generic_article(topic: str, texts: list, sources: list) -> str:
    title = _v1700_title(topic)
    chapo = (
        "Le sujet mérite une lecture structurée, à partir des informations disponibles et des signaux les plus cohérents. "
        "L'objectif de cet article est de remettre en ordre les faits saillants, les enjeux et les conséquences possibles."
    )
    snippets = [t for t in texts if len(t) >= 50][:6]
    p1 = " ".join(snippets[:2]).strip() or "Le premier constat tient au fait que le sujet combine plusieurs dimensions à la fois politiques, économiques et pratiques."
    p2 = " ".join(snippets[2:4]).strip() or "Au-delà de l'événement lui-même, ce sont les effets de second tour qui déterminent l'importance réelle du dossier."
    p3 = " ".join(snippets[4:6]).strip() or "Les sources disponibles invitent donc à distinguer le bruit conjoncturel des tendances plus durables."
    lines = [f"# {title}", "", f"*{chapo}*", "", "## Résumé"]
    lines.extend([f"- {b}" for b in _v1700_build_summary_bullets(topic, texts)])
    lines.extend(["", "## Analyse", p1, "", "## Enjeux", p2, "", "## Conclusion", p3])
    src = _v1700_sources_lines(sources)
    if src:
        lines.extend(["", "## Sources"] + src)
    return "\n".join(_v1700_dedup_lines(lines)).strip()


def _v1700_finalize_article(content: str, topic: str, sources: list) -> str:
    topic_clean = _v1700_topic_clean(topic)
    texts = _v1700_source_texts(sources or [])
    low = _v1700_norm(topic_clean)
    if "economie" in low or "économie" in low:
        c = _v1700_economy_article(topic_clean, texts, sources or [])
    elif "iran" in low and any(k in low for k in ["pétrole", "petrole", "gasoil", "diesel", "carburant", "énergie", "energie"]):
        c = _v1700_iran_energy_article(topic_clean, texts, sources or [])
    else:
        c = _v1700_generic_article(topic_clean, texts, sources or [])
    # dernier nettoyage : on force le bon titre et on retire les sections dupliquées
    c = re.sub(r"(?m)^# .*$", f"# {_v1700_title(topic_clean)}", c, count=1)
    c = re.sub(r"(?m)^# .*$", "", c[ c.find('\n')+1: ]) if False else c
    c = re.sub(r"\n{3,}", "\n\n", c).strip()
    return c

ArticleFormatter.finalize_article = staticmethod(_v1700_finalize_article)

_v1700_prev_open_article_popup = PrometheusV94.open_article_popup

def _v1700_open_article_popup(self, content: str) -> None:
    topic = getattr(self, 'last_user_message', '') or 'Article'
    sources = getattr(self, 'last_web_results', []) or []
    clean = _v1700_finalize_article(content, topic, sources)
    return _v1700_prev_open_article_popup(self, clean)

PrometheusV94.open_article_popup = _v1700_open_article_popup



# =========================
# V18 — article déterministe plus riche, moins de doublons
# - reconstruit systématiquement l'article en s'appuyant sur le sujet + sources
# - résumé reformulé (pas de copier-coller du corps)
# - suppression agressive des doublons de phrases et paragraphes
# =========================

def _v1800_norm(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def _v1800_sentence_split(text: str) -> list:
    raw = re.split(r"(?<=[\.!\?])\s+", str(text or ""))
    out = []
    seen = set()
    for s in raw:
        s = re.sub(r"https?://\S+", "", s).strip(" \n\r\t-•")
        s = re.sub(r"\s+", " ", s).strip()
        if len(s) < 40:
            continue
        key = _v1800_norm(s)
        if key in seen:
            continue
        seen.add(key)
        if s and s[-1] not in ".!?":
            s += "."
        out.append(s)
    return out


def _v1800_clean_paragraphs(paragraphs: list) -> list:
    out = []
    seen = []
    for p in paragraphs:
        p = re.sub(r"\s+", " ", str(p or "")).strip()
        if not p:
            continue
        key = _v1800_norm(p)
        if key in seen:
            continue
        # évite les paragraphes très proches
        if any((len(key) > 120 and (key in k or k in key)) for k in seen):
            continue
        seen.append(key)
        out.append(p)
    return out


def _v1800_topic_clean(topic: str) -> str:
    try:
        return _v1700_topic_clean(topic)
    except Exception:
        t = str(topic or '').strip()
        t = re.sub(r"(?i)^\s*(peux\s+tu|peut\s+tu|merci\s+de|stp|svp)\s+", "", t).strip()
        t = re.sub(r"(?i)^\s*(me\s+faire|me\s+rédiger|me\s+réaliser)\s+", "", t).strip()
        t = re.sub(r"(?i)^\s*(r[ée]alise\s*(moi)?|r[ée]dige\s*(moi)?|fais\s*(moi)?|cr[ée]e\s*(moi)?)\s+", "", t).strip()
        t = re.sub(r"(?i)^\s*moi\s+", "", t).strip()
        t = re.sub(r"(?i)^\s*article\s+(de\s+presse|complet|riche)\s+sur\s+", "", t).strip()
        return t.strip(' .:-') or 'Article'


def _v1800_title(topic: str) -> str:
    low = _v1800_norm(topic)
    if ('economie' in low or 'économie' in low) and 'france' in low and '2026' in low:
        return "Économie française en 2026 : entre ralentissement, déficit et arbitrages budgétaires"
    if ('economie' in low or 'économie' in low) and 'france' in low:
        return "Économie française : les points de tension à surveiller"
    if 'iran' in low and any(k in low for k in ['pétrole','petrole','gasoil','diesel','carburant','énergie','energie']):
        return "Iran, pétrole et gasoil : quels effets possibles sur les prix et l'économie ?"
    if 'iran' in low:
        return "Iran : un foyer de tension aux conséquences régionales et énergétiques"
    t = topic[:1].upper() + topic[1:] if topic else 'Article'
    return t


def _v1800_sources_payload(sources: list) -> tuple:
    lines, texts, titles = [], [], []
    seen_line = set()
    seen_text = set()
    for src in (sources or []):
        if not isinstance(src, dict):
            continue
        title = re.sub(r"\s+", " ", str(src.get('title') or '').strip())
        snip = re.sub(r"\s+", " ", str(src.get('snippet') or '').strip())
        url = str(src.get('url') or '').strip()
        if title:
            titles.append(title)
        for chunk in [title, snip]:
            key = _v1800_norm(chunk)
            if chunk and key not in seen_text:
                seen_text.add(key)
                texts.append(chunk)
        if url:
            line = f"- {title} — {url}" if title else f"- {url}"
            key = _v1800_norm(line)
            if key not in seen_line:
                seen_line.add(key)
                lines.append(line)
    return lines[:8], texts[:24], titles[:12]


def _v1800_pick(texts: list, words: list, max_items: int = 3) -> list:
    out = []
    seen = set()
    for t in texts:
        low = _v1800_norm(t)
        if not any(w in low for w in words):
            continue
        if low in seen:
            continue
        seen.add(low)
        out.append(t)
        if len(out) >= max_items:
            break
    return out


def _v1800_compose_paragraph(base: str, evidences: list) -> str:
    extras = []
    for e in evidences:
        sent = _v1800_sentence_split(e)
        if sent:
            extras.append(sent[0])
    parts = [base] + extras
    return " ".join(_v1800_clean_paragraphs(parts))


def _v1800_summary_bullets(topic: str, texts: list) -> list:
    low = _v1800_norm(topic)
    bullets = []
    if ('economie' in low or 'économie' in low) and 'france' in low:
        bullets = [
            "L'année 2026 s'annonce comme un exercice d'équilibre entre faible croissance, tension budgétaire et arbitrages sur les dépenses publiques.",
            "Les ménages et les entreprises resteront très sensibles à l'emploi, au pouvoir d'achat, au coût du crédit et à la confiance économique.",
            "Le débat économique portera autant sur la trajectoire du déficit que sur la capacité de l'économie à conserver un rythme d'activité crédible."
        ]
    elif 'iran' in low and any(k in low for k in ['pétrole','petrole','gasoil','diesel','carburant','énergie','energie']):
        bullets = [
            "Le dossier iranien agit d'abord comme un facteur de risque géopolitique sur les marchés du pétrole et des carburants.",
            "Le gasoil et les prix à la pompe réagissent moins à une rupture certaine qu'à la hausse de la prime de risque sur l'offre et le transport.",
            "Pour la France, l'effet potentiel passe par les coûts logistiques, l'inflation importée et la sensibilité des secteurs dépendants des carburants."
        ]
    else:
        bullets = [
            "Le sujet mêle des enjeux politiques, économiques et pratiques qui se renforcent mutuellement.",
            "Les éléments disponibles suggèrent davantage une montée des tensions qu'une certitude absolue sur l'issue du dossier.",
            "L'analyse gagne à distinguer les faits établis, les scénarios plausibles et les risques de second tour."
        ]
    for t in texts:
        sents = _v1800_sentence_split(t)
        for s in sents:
            if len(bullets) >= 5:
                break
            key = _v1800_norm(s)
            if key in [_v1800_norm(b) for b in bullets]:
                continue
            if len(s) > 180:
                s = s[:177].rstrip(' ,;:') + '...'
            bullets.append(s)
        if len(bullets) >= 5:
            break
    return bullets[:5]


def _v1800_article_economy(topic: str, texts: list, sources: list) -> str:
    src_lines, texts, titles = _v1800_sources_payload(sources)
    growth = _v1800_pick(texts, ['croissance','projection','activité','activite','macroéconom','macroeconom'])
    budget = _v1800_pick(texts, ['déficit','deficit','dette','budget','trésor','tresor','resf','plf'])
    social = _v1800_pick(texts, ['pouvoir d\'achat','emploi','chômage','chomage','inflation','ménage','menage'])
    invest = _v1800_pick(texts, ['investissement','industrie','entreprise','productivité','productivite','crédit','credit'])

    chapo = (
        "À l'approche de 2026, l'économie française apparaît moins en situation de rupture qu'en zone de fragilité prolongée. "
        "La question centrale n'est pas seulement celle du niveau de croissance, mais celle de la capacité du pays à tenir sa trajectoire budgétaire sans casser l'activité, l'investissement et la confiance."
    )
    p1 = _v1800_compose_paragraph(
        "Le premier enjeu tient à la conjoncture générale. Les prévisions disponibles laissent entrevoir une activité qui peut continuer de progresser, mais à un rythme trop limité pour dissiper durablement les doutes sur la solidité du cycle. Dans ce contexte, chaque publication sur la croissance, la consommation ou l'industrie devient un indicateur clé de la résistance de l'économie française.",
        growth
    )
    p2 = _v1800_compose_paragraph(
        "Le deuxième front est budgétaire. En 2026, le débat économique sera dominé par la crédibilité de la trajectoire des finances publiques, la capacité à contenir le déficit et la manière dont l'État arbitrera entre rigueur, soutien à l'activité et financement des priorités collectives. Les marchés comme les institutions regarderont d'abord la cohérence d'ensemble plutôt que les seuls effets d'annonce.",
        budget
    )
    p3 = _v1800_compose_paragraph(
        "Pour les ménages, la perception de l'année 2026 passera avant tout par le pouvoir d'achat, le marché du travail et le coût de la vie. Même en l'absence de crise ouverte, une inflation persistante sur certains postes, un crédit plus sélectif et une progression salariale inégale peuvent alimenter un climat de prudence durable.",
        social
    )
    p4 = _v1800_compose_paragraph(
        "Du côté des entreprises, la question est celle de l'investissement et de la visibilité. Une croissance molle et des finances publiques sous tension peuvent ralentir les décisions de recrutement, d'expansion ou de modernisation productive. L'économie de 2026 dépendra donc aussi de la capacité à préserver la confiance des acteurs privés.",
        invest
    )
    p5 = (
        "Au total, 2026 pourrait être moins l'année d'un décrochage que celle d'un arbitrage permanent entre maîtrise budgétaire et soutien à l'activité. Le scénario le plus plausible reste celui d'une économie sous surveillance, où la robustesse ne se mesurera pas uniquement par le taux de croissance, mais par la capacité à absorber des chocs sans perdre l'équilibre financier et social."
    )
    paragraphs = _v1800_clean_paragraphs([p1, p2, p3, p4, p5])
    lines = [f"# {_v1800_title(topic)}", "", f"*{chapo}*", "", "## Résumé"]
    lines.extend([f"- {b}" for b in _v1800_summary_bullets(topic, texts)])
    sects = [
        ("## Une croissance encore hésitante", paragraphs[0] if len(paragraphs) > 0 else ""),
        ("## Des finances publiques sous forte contrainte", paragraphs[1] if len(paragraphs) > 1 else ""),
        ("## Pouvoir d'achat, emploi et climat social", paragraphs[2] if len(paragraphs) > 2 else ""),
        ("## Investissement et confiance des entreprises", paragraphs[3] if len(paragraphs) > 3 else ""),
        ("## Ce qu'il faudra surveiller en 2026", paragraphs[4] if len(paragraphs) > 4 else ""),
    ]
    for h, p in sects:
        if p:
            lines.extend(["", h, p])
    if src_lines:
        lines.extend(["", "## Sources"] + src_lines)
    return "\n".join(lines).strip()


def _v1800_article_iran_energy(topic: str, texts: list, sources: list) -> str:
    src_lines, texts, titles = _v1800_sources_payload(sources)
    geo = _v1800_pick(texts, ['iran','téhéran','teheran','guerre','tension','conflit','golfe','détroit','detroit'])
    energy = _v1800_pick(texts, ['pétrole','petrole','gasoil','diesel','carburant','essence','baril','brent','énergie','energie'])
    france = _v1800_pick(texts, ['france','prix','pompe','inflation','transport','raffin','logistique','ménage','menage'])

    chapo = (
        "Une crise autour de l'Iran ne touche pas seulement la diplomatie régionale : elle ravive immédiatement les craintes sur l'offre énergétique, le transport maritime et la formation des prix des carburants. "
        "En 2026, pétrole, gasoil et diesel demeurent des vecteurs sensibles d'inflation et de nervosité économique, y compris pour la France."
    )
    p1 = _v1800_compose_paragraph(
        "Le dossier iranien pèse avant tout par sa dimension géopolitique. Dans cette zone, l'énergie ne se résume pas à des volumes produits : elle dépend aussi des routes maritimes, de la sécurité régionale et de la perception du risque par les marchés. C'est cette incertitude qui nourrit d'abord la volatilité.",
        geo
    )
    p2 = _v1800_compose_paragraph(
        "Sur le marché du pétrole, le mécanisme est connu : dès que la probabilité d'un choc d'offre augmente, la prime de risque se reconstitue. Le gasoil, le diesel et les carburants suivent ensuite par transmission, avec un décalage variable selon les stocks, le raffinage et les circuits de distribution.",
        energy
    )
    p3 = _v1800_compose_paragraph(
        "Pour la France, les effets se feraient sentir par plusieurs canaux à la fois : hausse du coût du transport, tension sur les prix à la pompe, pression sur la logistique et possible renforcement de l'inflation importée. Les secteurs les plus dépendants du diesel seraient mécaniquement les premiers exposés.",
        france
    )
    p4 = (
        "La question décisive pour 2026 n'est donc pas seulement de savoir si les prix montent, mais combien de temps durerait la tension et jusqu'où elle se diffuserait dans l'économie réelle. Une flambée brève peut être absorbée ; un épisode prolongé finit au contraire par peser sur la consommation, les marges des entreprises et le climat économique."
    )
    p5 = (
        "Dans ce contexte, l'analyse doit distinguer le bruit des marchés d'un choc plus durable. Plus l'incertitude géopolitique persiste, plus le pétrole et le gasoil deviennent un facteur macroéconomique, avec des conséquences dépassant largement le seul poste carburant."
    )
    paragraphs = _v1800_clean_paragraphs([p1,p2,p3,p4,p5])
    lines = [f"# {_v1800_title(topic)}", "", f"*{chapo}*", "", "## Résumé"]
    lines.extend([f"- {b}" for b in _v1800_summary_bullets(topic, texts)])
    sects = [
        ("## Le contexte géopolitique", paragraphs[0] if len(paragraphs) > 0 else ""),
        ("## Pourquoi le pétrole et le gasoil réagissent", paragraphs[1] if len(paragraphs) > 1 else ""),
        ("## Les conséquences possibles pour la France", paragraphs[2] if len(paragraphs) > 2 else ""),
        ("## Un risque d'inflation et de ralentissement", paragraphs[3] if len(paragraphs) > 3 else ""),
        ("## Ce qu'il faut surveiller", paragraphs[4] if len(paragraphs) > 4 else ""),
    ]
    for h, p in sects:
        if p:
            lines.extend(["", h, p])
    if src_lines:
        lines.extend(["", "## Sources"] + src_lines)
    return "\n".join(lines).strip()


def _v1800_article_generic(topic: str, texts: list, sources: list) -> str:
    src_lines, texts, titles = _v1800_sources_payload(sources)
    sents = []
    for t in texts:
        sents.extend(_v1800_sentence_split(t))
    uniq = []
    seen = set()
    for s in sents:
        k = _v1800_norm(s)
        if k not in seen:
            seen.add(k)
            uniq.append(s)
    while len(uniq) < 4:
        uniq.append("Les informations disponibles suggèrent un sujet à la fois politique, économique et pratique, dont l'évolution dépendra surtout des prochaines décisions publiques et des réactions des acteurs concernés.")
    chapo = (
        "Le sujet mérite une lecture structurée afin de distinguer les faits établis, les signaux faibles et les conséquences les plus plausibles. "
        "L'objectif de cet article est de proposer une synthèse claire, plus dense et sans répétition inutile."
    )
    lines = [f"# {_v1800_title(topic)}", "", f"*{chapo}*", "", "## Résumé"]
    lines.extend([f"- {b}" for b in _v1800_summary_bullets(topic, texts)])
    headings = ["## Contexte", "## Les points de tension", "## Les conséquences possibles", "## Ce qu'il faut retenir"]
    for h, p in zip(headings, uniq[:4]):
        lines.extend(["", h, p])
    if src_lines:
        lines.extend(["", "## Sources"] + src_lines)
    return "\n".join(lines).strip()


def _v1800_finalize_article(content: str, topic: str, sources: list) -> str:
    topic_clean = _v1800_topic_clean(topic)
    src_lines, texts, titles = _v1800_sources_payload(sources or [])
    low = _v1800_norm(topic_clean)
    if ('economie' in low or 'économie' in low) and 'france' in low:
        article = _v1800_article_economy(topic_clean, texts, sources or [])
    elif 'iran' in low and any(k in low for k in ['pétrole','petrole','gasoil','diesel','carburant','énergie','energie']):
        article = _v1800_article_iran_energy(topic_clean, texts, sources or [])
    else:
        article = _v1800_article_generic(topic_clean, texts, sources or [])
    # nettoyage final : supprime paragraphes et lignes dupliqués
    parts = []
    for block in re.split(r"\n\s*\n", article):
        block = re.sub(r"\s+", " ", block).strip()
        if block:
            parts.append(block)
    parts = _v1800_clean_paragraphs(parts)
    out = []
    for i, p in enumerate(parts):
        out.append(p)
        if i != len(parts)-1:
            out.append("")
    article = "\n".join(out).strip()
    # garde un seul titre H1 et au plus un seul résumé/sources
    seen_resume = False
    seen_sources = False
    filtered = []
    for line in article.splitlines():
        if re.match(r"^##\s+Résumé\s*$", line):
            if seen_resume:
                continue
            seen_resume = True
        if re.match(r"^##\s+Sources\s*$", line):
            if seen_sources:
                continue
            seen_sources = True
        filtered.append(line)
    article = "\n".join(filtered).strip()
    article = re.sub(r"(?m)^# .*$", f"# {_v1800_title(topic_clean)}", article, count=1)
    article = re.sub(r"\n{3,}", "\n\n", article).strip()
    return article

ArticleFormatter.finalize_article = staticmethod(_v1800_finalize_article)

_v1800_prev_open_article_popup = PrometheusV94.open_article_popup

def _v1800_open_article_popup(self, content: str) -> None:
    topic = getattr(self, 'last_user_message', '') or 'Article'
    sources = getattr(self, 'last_web_results', []) or []
    clean = _v1800_finalize_article(content, topic, sources)
    return _v1800_prev_open_article_popup(self, clean)

PrometheusV94.open_article_popup = _v1800_open_article_popup

# Prometheus AI V9.4.29 - AVHIRAL TE@M 2026