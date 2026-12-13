import json
import random
import re

from django import forms
from django.contrib import messages
from django.db.models import Count, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from config.ratelimit import rate_limit
from game.models import Game
from . import generator
from .editor import build_cards
from .importer import DeckImportError, import_deck
from .models import Card, Deck
from .ownership import adopt_token, code_to_token, get_token, my_decks, token_to_code

MAX_DECKS_PER_USER = 20
TEMPLATE_Q = Q(text__contains="{nombre}") | Q(text__contains="{otro}")
PREVIEW_BLACKS = 6    # cartas negras que se muestran en la vista previa de cada mazo
PREVIEW_WHITES = 12   # y blancas


class ImportForm(forms.Form):
    file = forms.FileField()


class DeckForm(forms.Form):
    name = forms.CharField(max_length=100, min_length=2, strip=True)
    description = forms.CharField(max_length=300, required=False, strip=True)


def in_active_game(deck):
    """Borrar cartas de un mazo en uso rompería la partida en curso."""
    return Game.objects.filter(decks=deck, state__in=[Game.PLAYING, Game.JUDGING]).exists()


def deck_list(request):
    decks = my_decks(request).annotate(
        whites=Count("cards", filter=Q(cards__kind=Card.WHITE)),
        blacks=Count("cards", filter=Q(cards__kind=Card.BLACK)),
    ).order_by("-created_at")
    decks = list(decks)
    for d in decks:
        d.is_template = d.cards.filter(TEMPLATE_Q).exists()  # tiene {nombre}/{otro}: se usa en "Generar mazo"
  # unas cartas al azar para la vista previa "barajando" (pocas, para no cargar la página)
        sample = [{"kind": "black", "text": c.text, "pick": c.pick}
                  for c in d.cards.filter(kind=Card.BLACK).order_by("?")[:PREVIEW_BLACKS]]
        sample += [{"kind": "white", "text": c.text, "pick": 1}
                   for c in d.cards.filter(kind=Card.WHITE).order_by("?")[:PREVIEW_WHITES]]
        d.preview = sample
        d.preview_id = f"preview-{d.pk}"
    return render(request, "decks/list.html", {"decks": decks})


@rate_limit("import", limit=10, window=3600)
def import_view(request):
    form = ImportForm(request.POST or None, request.FILES or None)
    error = None
    if request.method == "POST" and form.is_valid():
        if my_decks(request).count() >= MAX_DECKS_PER_USER:
            error = f"Llegaste al máximo de {MAX_DECKS_PER_USER} mazos. Borrá alguno."
        else:
            token = get_token(request, create=True)
            try:
                import_deck(form.cleaned_data["file"].read(), uploader_token=token)
            except DeckImportError as e:
                error = str(e)
            else:
                messages.success(request, "Mazo importado.")
                return redirect("decks:list")
    return render(request, "decks/import.html", {"form": form, "error": error})


@rate_limit("deck_new", limit=20, window=3600)
def deck_new(request):
    form = DeckForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if my_decks(request).count() >= MAX_DECKS_PER_USER:
            form.add_error(None, f"Llegaste al máximo de {MAX_DECKS_PER_USER} mazos.")
        else:
            deck = Deck.objects.create(
                name=form.cleaned_data["name"],
                description=form.cleaned_data["description"],
                uploader_token=get_token(request, create=True),
            )
            return redirect("decks:edit", pk=deck.pk)
    return render(request, "decks/new.html", {"form": form})


@rate_limit("deck_edit", limit=150, window=600)
def deck_edit(request, pk):
    deck = get_object_or_404(my_decks(request), pk=pk)  # solo el dueño
    errors = []
    values = {"white": "", "black": ""}

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "details":
            form = DeckForm(request.POST)
            if form.is_valid():
                deck.name = form.cleaned_data["name"]
                deck.description = form.cleaned_data["description"]
                deck.save()
                messages.success(request, "Datos guardados.")
                return redirect("decks:edit", pk=deck.pk)
            errors.append("El nombre debe tener entre 2 y 100 caracteres.")

        elif action == "add_cards":
            values = {"white": request.POST.get("white", ""), "black": request.POST.get("black", "")}
            to_create, errors, skipped = build_cards(deck, values["white"], values["black"])
            if not errors:
                Card.objects.bulk_create(to_create)
                deck.save()  # actualiza updated_at
                msg = f"Se agregaron {len(to_create)} cartas."
                if skipped:
                    msg += f" Se omitieron {skipped} repetidas."
                messages.success(request, msg)
                return redirect("decks:edit", pk=deck.pk)

        elif action == "delete_cards":
            if in_active_game(deck):
                errors.append("El mazo se está usando en una partida en curso.")
            else:
                ids = [int(i) for i in request.POST.getlist("delete")[:1100]
                       if i.isdigit() and len(i) <= 9]
                qs = deck.cards.filter(id__in=ids)
                n = qs.count()
                qs.delete()
                deck.save()
                messages.success(request, f"Se borraron {n} cartas.")
                return redirect("decks:edit", pk=deck.pk)

        elif action == "toggle_share":
            deck.is_shared = not deck.is_shared
            deck.save()
            if deck.is_shared:
                deck.ensure_share_code()
            messages.success(request, "Ahora el mazo es compartible." if deck.is_shared
                             else "Dejaste de compartir el mazo.")
            return redirect("decks:edit", pk=deck.pk)

    share_url = None
    if deck.is_shared and deck.share_code:
        share_url = request.build_absolute_uri(reverse("decks:preview", args=[deck.share_code]))
    return render(request, "decks/edit.html", {
        "deck": deck,
        "whites": deck.cards.filter(kind=Card.WHITE).order_by("id"),
        "blacks": deck.cards.filter(kind=Card.BLACK).order_by("id"),
        "errors": errors,
        "values": values,
        "share_url": share_url,
    })


def deck_export(request, pk):
    deck = get_object_or_404(my_decks(request), pk=pk)
    data = {
        "name": deck.name,
        "description": deck.description,
        "black": [{"text": c.text, "pick": c.pick}
                  for c in deck.cards.filter(kind=Card.BLACK).order_by("id")],
        "white": [c.text for c in deck.cards.filter(kind=Card.WHITE).order_by("id")],
    }
    resp = HttpResponse(json.dumps(data, ensure_ascii=False, indent=2),
                        content_type="application/json; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{slugify(deck.name) or "mazo"}.json"'
    return resp


@require_POST
def deck_delete(request, pk):
    deck = get_object_or_404(my_decks(request), pk=pk)
    if in_active_game(deck):
        messages.error(request, "El mazo se está usando en una partida en curso.")
        return redirect("decks:edit", pk=deck.pk)
    deck.delete()
    messages.success(request, "Mazo borrado.")
    return redirect("decks:list")


def deck_preview(request, code):
    """Vista de solo lectura de un mazo compartido (se entra con el código)."""
    deck = get_object_or_404(Deck, share_code=code.upper())
    token = get_token(request)
    is_owner = bool(token and deck.uploader_token and str(deck.uploader_token) == token)
    if not (deck.is_shared or deck.is_public or is_owner):
        raise Http404
    return render(request, "decks/preview.html", {
        "deck": deck,
        "whites": deck.cards.filter(kind=Card.WHITE).order_by("id"),
        "blacks": deck.cards.filter(kind=Card.BLACK).order_by("id"),
    })

@rate_limit("recover", limit=15, window=3600)
def recovery(request):
    """Muestra el código de recuperación de este navegador y permite ingresar el de otro dispositivo."""
    error = None
    if request.method == "POST":
        token = code_to_token(request.POST.get("code", ""))
        if not token:
            error = "Ese código no es válido. Revisá que esté completo (son 26 letras y números)."
        else:
            moved = adopt_token(request, token)
            n = my_decks(request).count()
            messages.success(request, f"Listo: ahora ves tus mazos en este dispositivo ({n}).")
            return redirect("decks:list")
    token = get_token(request, create=True)
    return render(request, "decks/recovery.html", {"code": token_to_code(token), "error": error})


# ---------- generador de mazos (plantilla + lista de nombres) ----------

def _generator_sources(request):
    """Plantillas disponibles: las que vienen con la app y los mazos propios que tengan {nombre}/{otro}."""
    out = []
    for t in generator.builtin_templates():
        out.append({"key": "builtin:" + t["slug"], "label": t["name"], "description": t["description"],
                    "stats": generator.template_stats(t["black"], t["white"])})
    mine = my_decks(request).filter(Q(cards__text__contains="{nombre}") | Q(cards__text__contains="{otro}"))
    for d in mine.distinct().order_by("-created_at"):
        blacks, whites = d.cards.filter(kind=Card.BLACK), d.cards.filter(kind=Card.WHITE)
        out.append({"key": f"deck:{d.pk}", "label": f"{d.name} (mi plantilla)", "description": d.description,
                    "stats": {"black": blacks.count(), "white": whites.count(),
                              "tb": blacks.filter(TEMPLATE_Q).count(), "tw": whites.filter(TEMPLATE_Q).count()}})
    return out


def _load_source(request, key):
    """(nombre, negras, blancas) de la plantilla elegida, o None."""
    kind, _, ident = str(key).partition(":")
    if kind == "builtin":
        t = generator.load_builtin(ident)
        return (t["name"], t["black"], t["white"]) if t else None
    if kind == "deck" and ident.isdigit():
        deck = my_decks(request).filter(pk=int(ident)).first()
        if deck is None:
            return None
        return (deck.name,
                list(deck.cards.filter(kind=Card.BLACK).order_by("id").values_list("text", flat=True)),
                list(deck.cards.filter(kind=Card.WHITE).order_by("id").values_list("text", flat=True)))
    return None


@rate_limit("deck_generate", limit=30, window=3600)
def deck_generate(request):
    sources = _generator_sources(request)
    keys = [s["key"] for s in sources]
    values = {"source": request.GET.get("source") or (f"deck:{request.GET['deck']}" if request.GET.get("deck", "").isdigit() else ""),
              "name": "", "names": "", "per": "1"}
    if values["source"] not in keys:
        values["source"] = keys[0] if keys else ""
    errors, preview = [], None

    if request.method == "POST":
        values = {"source": request.POST.get("source", ""), "name": request.POST.get("name", "").strip(),
                  "names": request.POST.get("names", ""), "per": request.POST.get("per", "1")}
        action = request.POST.get("action", "create")
        src = _load_source(request, values["source"])
        people, result = [], None
        if src is None:
            errors.append("Elegí una plantilla.")
        try:
            people = generator.parse_names(values["names"])
        except generator.GeneratorError as e:
            errors.append(str(e))
        if src is not None and people and not errors:
            try:
                result = generator.generate(src[1], src[2], people, values["per"])
            except generator.GeneratorError as e:
                errors.append(str(e))
        if result is not None and not errors:
            if action == "preview":
                preview = {
                    "black": random.sample(result["gen_black"], min(4, len(result["gen_black"]))),
                    "white": random.sample(result["gen_white"], min(8, len(result["gen_white"]))),
                    "total_black": len(result["black"]), "total_white": len(result["white"]),
                    "notes": result["notes"], "people": people,
                }
            else:
                deck_name = values["name"] or re.sub(r"\s*\(plantilla\)\s*$", "", src[0], flags=re.I)
                if not 2 <= len(deck_name) <= 100:
                    errors.append("El nombre del mazo debe tener entre 2 y 100 caracteres.")
                elif my_decks(request).count() >= MAX_DECKS_PER_USER:
                    errors.append(f"Llegaste al máximo de {MAX_DECKS_PER_USER} mazos. Borrá alguno.")
                else:
                    payload = {"name": deck_name,
                               "description": f"Generado desde «{src[0]}» con {len(people)} nombre{'s' if len(people) != 1 else ''}.",
                               "black": result["black"], "white": result["white"]}
                    try:
                        deck = import_deck(json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                           uploader_token=get_token(request, create=True))
                    except DeckImportError as e:
                        errors.append(str(e))
                    else:
                        msg = f"Mazo «{deck.name}» generado: {len(result['black'])} negras y {len(result['white'])} blancas."
                        if result["notes"]:
                            msg += " " + " ".join(result["notes"])
                        messages.success(request, msg)
                        return redirect("decks:list")

    return render(request, "decks/generate.html", {
        "sources": sources, "values": values, "errors": errors, "preview": preview,
        "per_choices": generator.PER_CHOICES.items(), "max_names": generator.MAX_NAMES,
    })