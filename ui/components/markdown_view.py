"""Streaming Markdown renderer with syntax-highlighted, copyable code blocks.

Markdown is rendered by Qt's native importer; fenced code blocks are swapped
for placeholder tokens, then replaced with highlighted HTML tables carrying a
``copy://`` anchor that copies the raw code to the clipboard.
"""

from __future__ import annotations

import html
import re

from PyQt6.QtCore import Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QPalette, QTextCursor, QTextOption
from PyQt6.QtWidgets import QSizePolicy, QTextBrowser

from core.config_manager import UIConfig
from ui.text_scale import text_scale

_FENCE = re.compile(r"```([\w+#.-]*)[ \t]*\n(.*?)(?:```|\Z)", re.DOTALL)
_INLINE_CODE = re.compile(r"(`[^`\n]+`)")
_WIN_PATH = re.compile(r"([A-Za-z]:\\[^\s`\"'<>\)\]]+)")
_TOKEN = "HEROCODEBLOCK{index}XEND"

_DISPLAY_DOLLAR_MATH = re.compile(r"\$\$(.+?)\$\$", re.DOTALL)
_DISPLAY_BRACKET_MATH = re.compile(r"\\\[(.+?)\\\]", re.DOTALL)
_INLINE_PAREN_MATH = re.compile(r"\\\((.+?)\\\)")
_INLINE_DOLLAR_MATH = re.compile(r"(?<!\\)\$([^\$\n]+?)(?<!\\)\$")
_FRAC_RE = re.compile(r"\\(?:d|t)?frac\{([^{}]+)\}\{([^{}]+)\}")
_SQRT_RE = re.compile(r"\\sqrt\{([^{}]+)\}")
_TEXT_WRAP_RE = re.compile(r"\\(?:text|mathrm|mathbf|mathit|textbf|textit|operatorname)\{([^{}]+)\}")
_SUP_BRACE_RE = re.compile(r"\^\{([^{}]+)\}")
_SUP_CHAR_RE = re.compile(r"\^([0-9a-zA-Z+-])")
_SUB_BRACE_RE = re.compile(r"_\{([^{}]+)\}")
_SUB_CHAR_RE = re.compile(r"_([0-9aehiklmnoprstx+-])")

_SUP_MAP = str.maketrans("0123456789+-=()in", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁱⁿ")
_SUB_MAP = str.maketrans("0123456789+-=()aehiklmnoprstx", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢₖₗₘₙₒₚᵣₛₜₓ")
_LATEX_SYMBOLS: tuple[tuple[str, str], ...] = (
    (r"\times", "×"),
    (r"\cdot", "·"),
    (r"\div", "÷"),
    (r"\pm", "±"),
    (r"\mp", "∓"),
    (r"\leq", "≤"),
    (r"\le", "≤"),
    (r"\geq", "≥"),
    (r"\ge", "≥"),
    (r"\neq", "≠"),
    (r"\ne", "≠"),
    (r"\approx", "≈"),
    (r"\equiv", "≡"),
    (r"\infty", "∞"),
    (r"\rightarrow", "→"),
    (r"\leftarrow", "←"),
    (r"\Rightarrow", "⇒"),
    (r"\to", "→"),
    (r"\circ", "°"),
    (r"\theta", "θ"),
    (r"\alpha", "α"),
    (r"\beta", "β"),
    (r"\gamma", "γ"),
    (r"\delta", "δ"),
    (r"\Delta", "Δ"),
    (r"\sigma", "σ"),
    (r"\Sigma", "Σ"),
    (r"\lambda", "λ"),
    (r"\omega", "ω"),
    (r"\Omega", "Ω"),
    (r"\pi", "π"),
    (r"\mu", "μ"),
    (r"\sum", "∑"),
    (r"\int", "∫"),
    (r"\sin", "sin"),
    (r"\cos", "cos"),
    (r"\tan", "tan"),
    (r"\log", "log"),
    (r"\ln", "ln"),
    (r"\lim", "lim"),
    (r"\left", ""),
    (r"\right", ""),
    (r"\,", " "),
    (r"\;", " "),
    (r"\:", " "),
    (r"\!", ""),
)


def _format_latex_expr(expr: str) -> str:
    s = expr.strip().replace(r"\\", "\n")
    for _ in range(3):
        s = _TEXT_WRAP_RE.sub(r"\1", s)
        s = re.sub(r"\\(?:overline|bar)\{([^{}]+)\}", lambda m: m.group(1) + "\u0304", s)
        s = re.sub(r"\\hat\{([^{}]+)\}", lambda m: m.group(1) + "\u0302", s)
        s = re.sub(r"\\vec\{([^{}]+)\}", lambda m: m.group(1) + "\u20d7", s)
        s = _FRAC_RE.sub(r"\1/\2", s)
        s = _SQRT_RE.sub(lambda m: f"√{m.group(1)}" if len(m.group(1)) <= 2 else f"√({m.group(1)})", s)
    for cmd, repl in _LATEX_SYMBOLS:
        s = s.replace(cmd, repl)
    s = s.replace(r"\%", "%").replace("°", "°")
    s = _SUP_BRACE_RE.sub(
        lambda m: m.group(1).translate(_SUP_MAP)
        if all(ch in "0123456789+-=()in" for ch in m.group(1))
        else f"^({m.group(1)})",
        s,
    )
    s = _SUP_CHAR_RE.sub(
        lambda m: m.group(1).translate(_SUP_MAP) if m.group(1) in "0123456789+-in" else f"^{m.group(1)}",
        s,
    )
    s = _SUB_BRACE_RE.sub(
        lambda m: m.group(1).translate(_SUB_MAP)
        if all(ch in "0123456789+-=()aehiklmnoprstx" for ch in m.group(1))
        else f"_({m.group(1)})",
        s,
    )
    s = _SUB_CHAR_RE.sub(
        lambda m: m.group(1).translate(_SUB_MAP),
        s,
    )
    s = re.sub(r"[{}]", "", s)
    return "\n".join(re.sub(r"[ \t]{2,}", " ", line).strip() for line in s.splitlines()).strip()


def latex_to_readable(text: str) -> str:
    """Convert raw LaTeX math ($...$, $$...$$, \\frac, etc.) into plain Unicode math."""
    if not text or ("$" not in text and "\\" not in text):
        return text

    def _inline_sub(m: re.Match) -> str:
        inner = m.group(1)
        # Preserve currency prose like "$100 or $200".
        if re.match(r"^\d+(?:[.,]\d+)?\s+[A-Za-z]", inner.strip()) and "\\" not in inner and "=" not in inner:
            return m.group(0)
        return _format_latex_expr(inner)

    out = _DISPLAY_DOLLAR_MATH.sub(lambda m: f"\n\n{_format_latex_expr(m.group(1))}\n\n", text)
    out = _DISPLAY_BRACKET_MATH.sub(lambda m: f"\n\n{_format_latex_expr(m.group(1))}\n\n", out)
    out = _INLINE_PAREN_MATH.sub(lambda m: _format_latex_expr(m.group(1)), out)
    out = _INLINE_DOLLAR_MATH.sub(_inline_sub, out)
    # Catch bare \frac{a}{b} or \sqrt{x} left unquoted outside $...$ delimiters.
    if "\\" in out:
        out = _FRAC_RE.sub(r"\1/\2", out)
        out = _SQRT_RE.sub(lambda m: f"√{m.group(1)}" if len(m.group(1)) <= 2 else f"√({m.group(1)})", out)
        for cmd, repl in _LATEX_SYMBOLS[:18]:
            out = out.replace(cmd, repl)
    return re.sub(r"\n{3,}", "\n\n", out)

_KEYWORDS: dict[str, set[str]] = {
    "python": {
        "def", "class", "return", "if", "elif", "else", "for", "while", "import",
        "from", "as", "with", "try", "except", "finally", "raise", "pass", "break",
        "continue", "lambda", "yield", "async", "await", "None", "True", "False",
        "and", "or", "not", "in", "is", "global", "nonlocal", "assert", "del",
    },
    "javascript": {
        "const", "let", "var", "function", "return", "if", "else", "for", "while",
        "class", "new", "import", "from", "export", "default", "async", "await",
        "try", "catch", "finally", "throw", "typeof", "instanceof", "null",
        "undefined", "true", "false", "this", "switch", "case", "break", "continue",
        "of", "in", "do", "yield", "delete", "void",
    },
    "bash": {
        "if", "then", "else", "elif", "fi", "for", "while", "do", "done", "case",
        "esac", "function", "in", "echo", "exit", "return", "local", "export",
        "set", "source", "cd", "sudo",
    },
    "sql": {
        "select", "from", "where", "insert", "into", "values", "update", "set",
        "delete", "join", "left", "right", "inner", "outer", "on", "group", "by",
        "order", "having", "limit", "create", "table", "index", "drop", "alter",
        "and", "or", "not", "null", "as", "distinct", "count", "sum", "avg",
    },
}
_KEYWORDS["py"] = _KEYWORDS["python"]
_KEYWORDS["js"] = _KEYWORDS["javascript"]
_KEYWORDS["ts"] = _KEYWORDS["javascript"]
_KEYWORDS["typescript"] = _KEYWORDS["javascript"]
_KEYWORDS["shell"] = _KEYWORDS["bash"]
_KEYWORDS["sh"] = _KEYWORDS["bash"]
_KEYWORDS["powershell"] = _KEYWORDS["bash"] | {"param", "foreach", "begin", "process", "end"}
_KEYWORDS["json"] = {"true", "false", "null"}

_HASH_COMMENT_LANGS = {"python", "py", "bash", "sh", "shell", "yaml", "yml", "ruby", "rb", "toml", "powershell", "ps1", "r"}
_SLASH_COMMENT_LANGS = {"javascript", "js", "typescript", "ts", "java", "c", "cpp", "c++", "cs", "csharp", "go", "rust", "rs", "kotlin", "swift", "php", "css", "scss"}

_COLORS = {
    "keyword": "#bb9af7",
    "string": "#9ece6a",
    "comment": "#565f89",
    "number": "#ff9e64",
}

_PATTERN_CACHE: dict[str, re.Pattern] = {}
_HIGHLIGHT_CACHE: dict[tuple[str, str], str] = {}


def _pattern_for(lang: str) -> re.Pattern:
    cached = _PATTERN_CACHE.get(lang)
    if cached is not None:
        return cached
    parts: list[str] = []
    if lang in _HASH_COMMENT_LANGS:
        parts.append(r"(?P<comment>\#[^\n]*)")
    if lang in _SLASH_COMMENT_LANGS or not parts:
        parts.append(r"(?P<comment>//[^\n]*|/\*.*?\*/|<!--.*?-->)")
    if lang == "sql":
        parts.append(r"(?P<comment>--[^\n]*)")
    parts.append(r"(?P<string>\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)")
    parts.append(r"(?P<number>\b\d+(?:\.\d+)?\b)")
    keywords = _KEYWORDS.get(lang)
    if keywords:
        joined = "|".join(sorted((re.escape(k) for k in keywords), key=len, reverse=True))
        parts.append(rf"(?P<keyword>\b(?:{joined})\b)")
    pattern = re.compile("|".join(parts), re.DOTALL)
    _PATTERN_CACHE[lang] = pattern
    return pattern


def highlight_code(code: str, lang: str) -> str:
    lang = (lang or "").lower()
    key = (lang, code)
    cached = _HIGHLIGHT_CACHE.get(key)
    if cached is not None:
        return cached
    escaped = html.escape(code, quote=False)

    def _replace(match: re.Match) -> str:
        kind = match.lastgroup
        color = _COLORS.get(kind, "#c0caf5")
        weight = ' font-style="italic"' if kind == "comment" else ""
        return f'<span style="color:{color};"{weight}>{match.group(0)}</span>'

    result = _pattern_for(lang).sub(_replace, escaped)
    if len(_HIGHLIGHT_CACHE) > 256:
        _HIGHLIGHT_CACHE.clear()
    _HIGHLIGHT_CACHE[key] = result
    return result


class MarkdownView(QTextBrowser):
    copied = pyqtSignal(str)

    def __init__(self, ui_cfg: UIConfig, parent=None) -> None:
        super().__init__(parent)
        self._ui = ui_cfg
        self._code_blocks: list[str] = []
        self._source = ""
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setReadOnly(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setLineWrapMode(QTextBrowser.LineWrapMode.WidgetWidth)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)
        self.setFrameShape(QTextBrowser.Shape.NoFrame)
        self.setStyleSheet(
            f"QTextBrowser {{ background: transparent; border: none; color: {ui_cfg.text}; }}"
        )
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Text, QColor(ui_cfg.text))
        palette.setColor(QPalette.ColorRole.Base, Qt.GlobalColor.transparent)
        palette.setColor(QPalette.ColorRole.Link, QColor(ui_cfg.accent))
        self.setPalette(palette)
        font = self.font()
        font.setFamily("Segoe UI")
        font.setPointSize(max(6, int(round(10 * text_scale()))))
        self.setFont(font)
        self.document().setDocumentMargin(2)
        self.document().setDefaultStyleSheet(
            f"""
            a {{ color: {ui_cfg.accent}; text-decoration: none; }}
            p {{ margin-top: 2px; margin-bottom: 4px; }}
            h1, h2, h3 {{ color: {ui_cfg.text}; margin-top: 6px; margin-bottom: 4px; }}
            ul, ol {{ margin-top: 2px; margin-bottom: 4px; margin-left: 16px; }}
            li {{ margin-bottom: 2px; }}
            blockquote {{ color: {ui_cfg.muted_text}; border-left: 2px solid {ui_cfg.accent}; padding-left: 8px; margin-left: 4px; }}
            table {{ border-collapse: collapse; margin: 6px 0; }}
            th, td {{ border: 1px solid rgba(255, 255, 255, 0.08); padding: 4px 8px; }}
            th {{ background-color: rgba(122, 162, 247, 0.14); font-weight: 600; }}
            code {{ background-color: rgba(255, 255, 255, 0.08); padding: 1px 4px; font-family: Consolas, monospace; }}
            """
        )
        self.anchorClicked.connect(self._on_anchor)

    @staticmethod
    def _preserve_line_breaks(chunk: str) -> str:
        """Keep deliberate single-line breaks outside code/lists/tables intact."""
        lines = chunk.split("\n")
        if len(lines) <= 1:
            return chunk
        block_pat = re.compile(r"^\s*(?:$|#{1,6}\s|[-*+]\s|\d+[.)]\s|>\s|\||```|[-*_]{3,}\s*$)")
        out: list[str] = []
        for idx, line in enumerate(lines):
            if idx < len(lines) - 1 and not block_pat.match(line) and not block_pat.match(lines[idx + 1]):
                out.append(line.rstrip() + "  ")
            else:
                out.append(line)
        return "\n".join(out)

    def set_markdown(self, text: str) -> None:
        self._code_blocks = []
        self._source = text

        def _stash(match: re.Match) -> str:
            index = len(self._code_blocks)
            self._code_blocks.append(match.group(2).rstrip("\n"))
            lang = match.group(1) or ""
            self._block_langs[index] = lang
            return f"\n\n{_TOKEN.format(index=index)}\n\n"

        self._block_langs: dict[int, str] = {}
        processed = _FENCE.sub(_stash, text)
        parts = _INLINE_CODE.split(processed)
        for i in range(0, len(parts), 2):
            parts[i] = latex_to_readable(parts[i])
            parts[i] = _WIN_PATH.sub(lambda m: m.group(1).replace("\\", "\\\\"), parts[i])
            parts[i] = self._preserve_line_breaks(parts[i])
        processed = "".join(parts)
        self.setMarkdown(processed)
        for index, code in enumerate(self._code_blocks):
            self._insert_code_block(index, code, self._block_langs.get(index, ""))
        self._fit_height()
        QTimer.singleShot(0, self._fit_height)

    def set_text_scale(self, scale: float) -> None:
        scale = min(2.0, max(0.8, float(scale)))
        font = self.font()
        font.setFamily("Segoe UI")
        font.setPointSize(max(6, int(round(10 * scale))))
        self.setFont(font)
        if self._source:
            self.set_markdown(self._source)

    def _insert_code_block(self, index: int, code: str, lang: str) -> None:
        token = _TOKEN.format(index=index)
        found = self.document().find(token)
        if found.isNull():
            return
        cursor = QTextCursor(found)
        cursor.setPosition(found.selectionStart())
        cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
        label = html.escape(lang) if lang else "code"
        highlighted = highlight_code(code, lang)
        pt = max(6.0, 9.0 * text_scale())
        fragment = (
            '<table width="100%" cellspacing="0" cellpadding="6" '
            'style="background-color:#131622; border:none;">'
            "<tr><td>"
            f'<a href="copy://{index}" style="color:{self._ui.accent}; font-size:{pt:g}pt;">Copy</a>'
            f'<span style="color:{self._ui.muted_text}; font-size:{pt:g}pt;">&nbsp;&nbsp;{label}</span>'
            "</td></tr>"
            '<tr><td><pre style="font-family:Consolas,\'Courier New\',monospace; '
            f'font-size:{pt:g}pt; color:#c0caf5; white-space:pre-wrap; margin:0;">'
            f"{highlighted}</pre></td></tr></table>"
        )
        cursor.insertHtml(fragment)

    def _on_anchor(self, url: QUrl) -> None:
        if url.scheme() != "copy":
            return
        try:
            index = int(url.host() or url.path().lstrip("/"))
        except ValueError:
            return
        if 0 <= index < len(self._code_blocks):
            from PyQt6.QtWidgets import QApplication

            QApplication.clipboard().setText(self._code_blocks[index])
            self.copied.emit(self._block_langs.get(index, "") or "code")

    def _fit_height(self) -> None:
        vw = self.viewport().width()
        if vw <= 40:
            vw = max(120, self.width())
        doc = self.document()
        doc.setTextWidth(max(100, vw - 2))
        height = doc.documentLayout().documentSize().height()
        self.setFixedHeight(max(22, int(height) + 8))
        hbar = self.horizontalScrollBar()
        if hbar is not None and hbar.value() != 0:
            hbar.setValue(0)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._fit_height)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_height()