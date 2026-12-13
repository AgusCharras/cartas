"""Generador de mazos: toma una plantilla con {nombre} y {otro} y la completa con los nombres de un grupo.

Reglas de la plantilla (texto de una carta):
  {nombre}   -> un nombre de la lista
  {otro}     -> otro nombre distinto al de {nombre} en la misma carta
  {o/a}      -> concordancia: "o" si el último nombre nombrado es masculino y "a" si es femenino
                (sirve con cualquier par: {lo/la}, {el/la}, {todo/toda}, {del doctor/de la doctora})
Las cartas sin {nombre}/{otro} pasan tal cual.

En la lista de nombres, agregar (a) al final marca un nombre femenino: "Sofi (a)".
"""
import json
import random
import re
from pathlib import Path

TEMPLATES_DIR = Path(__file__).resolve().parent / "plantillas"
MAX_NAMES = 30
MAX_NAME_LEN = 30
MAX_CARDS_PER_KIND = 500   # igual que el importador
MAX_TEXT_LEN = 300

_TOKEN_RE = re.compile(r"\{(nombre|otro)\}|\{([^{}/|]*)/([^{}/|]*)\}")
_SLOT_RE = re.compile(r"\{(nombre|otro)\}")
_FEM_RE = re.compile(r"\s*[\(\[]\s*(a|f|ella|mujer|fem)\s*[\)\]]\s*$", re.IGNORECASE)
_SLUG_RE = re.compile(r"^[a-z0-9_-]{1,40}$")

PER_CHOICES = {"1": "Una carta por plantilla (con un nombre al azar)",
               "2": "Dos cartas por plantilla (con nombres distintos)",
               "all": "Una carta por cada nombre (más cartas)"}


class GeneratorError(Exception):
    pass


class Person:
    __slots__ = ("name", "fem")

    def __init__(self, name, fem=False):
        self.name, self.fem = name, fem

    def __repr__(self):
        return f"Person({self.name!r}, fem={self.fem})"


def parse_names(raw):
    """Texto con un nombre por línea (también sirve separar con comas) -> lista de Person sin repetidos."""
    people, seen = [], set()
    for part in re.split(r"[\n,;]+", str(raw or "")):
        part = part.strip()
        if not part:
            continue
        fem = False
        m = _FEM_RE.search(part)
        if m:
            fem, part = True, part[:m.start()]
        # Un "_" sería un hueco más en las negras y las llaves rompen las plantillas
        part = re.sub(r"[_{}\[\]\x00-\x1f\x7f]+", "", part)
        part = re.sub(r"\s+", " ", part).strip()[:MAX_NAME_LEN].strip()
        if not part or part.casefold() in seen:
            continue
        seen.add(part.casefold())
        people.append(Person(part, fem))
    if not people:
        raise GeneratorError("Escribí al menos un nombre.")
    if len(people) > MAX_NAMES:
        raise GeneratorError(f"Máximo {MAX_NAMES} nombres.")
    return people


def slots(text):
    """Placeholders de una carta, en orden de aparición y sin repetir."""
    out = []
    for m in _SLOT_RE.finditer(text):
        if m.group(1) not in out:
            out.append(m.group(1))
    return out


def has_placeholders(text):
    return bool(_SLOT_RE.search(text))


def render(text, picks):
    """picks: {"nombre": Person, "otro": Person}. Completa los nombres y la concordancia."""
    last = [picks.get("nombre") or picks.get("otro")]

    def sub(m):
        if m.group(1):
            person = picks[m.group(1)]
            last[0] = person
            return person.name
        fem = bool(last[0] and last[0].fem)
        return m.group(3) if fem else m.group(2)

    return _TOKEN_RE.sub(sub, text)


class _Cycle:
    """Reparte los nombres parejo: da todos una vez, mezclados, antes de repetir ninguno."""

    def __init__(self, people, rng):
        self.people, self.rng, self.queue = people, rng, []

    def take(self, avoid=()):
        for _ in range(2):
            for i, p in enumerate(self.queue):
                if p not in avoid:
                    return self.queue.pop(i)
            self.queue = self.rng.sample(self.people, len(self.people))
        raise GeneratorError("No alcanzan los nombres.")


def _expand(text, people, per, cycle, rng):
    sl = slots(text)
    need = len(sl)
    if need > len(people):
        return None  # la carta pide más nombres distintos de los que hay
    if per == "all":
        firsts = rng.sample(people, len(people))
    else:
        firsts = []
        for _ in range(min(int(per), len(people))):
            firsts.append(cycle.take(avoid=firsts))
    results = []
    for first in firsts:
        picks = {sl[0]: first}
        if need == 2:
            picks[sl[1]] = cycle.take(avoid=(first,))
        results.append(render(text, picks))
    return results


def generate(black, white, people, per="1", rng=None):
    """Devuelve dict con 'black', 'white' (textos listos), 'gen_black', 'gen_white' (los que salieron
    de plantillas) y 'notes'. Si se pasa el límite de cartas por tipo, se sortean las generadas."""
    if per not in PER_CHOICES:
        raise GeneratorError("Opción de cantidad inválida.")
    rng = rng or random.Random()
    cycle = _Cycle(people, rng)
    notes, result = [], {}
    skipped = 0
    for kind, cards in (("black", black), ("white", white)):
        static, generated = [], []
        for text in cards:
            text = str(text).strip()
            if not text:
                continue
            if not has_placeholders(text):
                static.append(text)
                continue
            out = _expand(text, people, per, cycle, rng)
            if out is None:
                skipped += 1
                continue
            generated.extend(out)
        seen = set()
        static = [t for t in static if not (t.casefold() in seen or seen.add(t.casefold()))]
        generated = [t for t in generated if not (t.casefold() in seen or seen.add(t.casefold()))]
        room = MAX_CARDS_PER_KIND - len(static)
        if len(generated) > room:
            cut = len(generated) - max(room, 0)
            generated = rng.sample(generated, max(room, 0))
            notes.append(f"Había demasiadas cartas {'negras' if kind == 'black' else 'blancas'}: "
                         f"se sortearon {cut} de las generadas para respetar el límite de {MAX_CARDS_PER_KIND}.")
        for t in static + generated:
            if len(t) > MAX_TEXT_LEN:
                raise GeneratorError("Una carta quedó demasiado larga con esos nombres. Probá con nombres más cortos.")
        result[kind] = static + generated
        result["gen_" + kind] = generated
    if skipped:
        notes.append(f"{skipped} carta(s) piden dos nombres distintos y se omitieron porque hay uno solo.")
    result["notes"] = notes
    return result


# ---- plantillas incluidas con la app (carpeta decks/plantillas/*.json) ----

def _read_template(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    black = [b["text"] if isinstance(b, dict) else str(b) for b in data.get("black", [])]
    white = [str(w) for w in data.get("white", [])]
    return {"slug": path.stem, "name": str(data.get("name", path.stem)), "description": str(data.get("description", "")),
            "black": black, "white": white}


def builtin_templates():
    if not TEMPLATES_DIR.is_dir():
        return []
    return [_read_template(p) for p in sorted(TEMPLATES_DIR.glob("*.json"))]


def load_builtin(slug):
    if not _SLUG_RE.match(str(slug or "")):
        return None
    path = TEMPLATES_DIR / f"{slug}.json"
    return _read_template(path) if path.is_file() else None


def template_stats(black, white):
    return {"black": len(black), "white": len(white),
            "tb": sum(1 for t in black if has_placeholders(t)),
            "tw": sum(1 for t in white if has_placeholders(t))}