import time

from channels.generic.websocket import AsyncJsonWebsocketConsumer
from channels.db import database_sync_to_async
from django.core.exceptions import ObjectDoesNotExist

from . import services
from .models import Player
from .services import GameError


class RoomConsumer(AsyncJsonWebsocketConsumer):

    async def connect(self):
        self.code = self.scope["url_route"]["kwargs"]["code"].upper()
        self.group = f"game_{self.code}"

        ids = await self.get_ids()
        if ids is None:
            await self.close(code=4403)  # no pertenece a esta sala
            return
        self.game_id, self.player_id, self.uploader_token = ids

        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()
        await self.run(services.mark_connected)
        await self.broadcast()

    async def disconnect(self, close_code):
        if hasattr(self, "group"):
            await self.channel_layer.group_discard(self.group, self.channel_name)
        if getattr(self, "player_id", None) is not None:
            await self.run(services.mark_disconnected)
            await self.broadcast()

    async def receive_json(self, content, **kwargs):
        if not isinstance(content, dict):
            return
        action = content.get("action")

        if action == "ping":  # latido: mantiene la presencia al día
            if await self.run(services.heartbeat):
                await self.broadcast()
            return

        if action == "chat":  # el chat no toca la base ni refresca el estado del juego
            await self.handle_chat(content.get("text"))
            return

        try:
            if action == "start_game":
                await self.run(services.start_game)

            elif action == "play_cards":
                ids = content.get("cards")
                if (not isinstance(ids, list) or len(ids) > 3
                        or not all(type(i) is int for i in ids)):
                    raise GameError("Jugada inválida.")
                gold = None
                golden = content.get("golden")
                if golden is not None:
                    if (not isinstance(golden, dict) or type(golden.get("slot")) is not int
                            or not isinstance(golden.get("text"), str)
                            or len(golden["text"]) > 1000):
                        raise GameError("Carta dorada inválida.")
                    gold = (golden["slot"], golden["text"])
                if not ids and gold is None:
                    raise GameError("Jugada inválida.")
                await self.run(services.play_cards, ids, gold)

            elif action == "reroll":
                cid = content.get("card")
                if type(cid) is not int:
                    raise GameError("Carta inválida.")
                await self.run(services.reroll_card, cid)

            elif action == "reveal":
                sid = content.get("submission")
                if type(sid) is not int:
                    raise GameError("Jugada inválida.")
                await self.run(services.reveal_submission, sid)

            elif action == "pick_winner":
                sid = content.get("submission")
                if type(sid) is not int:
                    raise GameError("Jugada inválida.")
                await self.run(services.pick_winner, sid)

            elif action == "leave":
                await self.run(services.remove_player, self.player_id)

            elif action == "kick":
                target = content.get("player")
                if type(target) is not int:
                    raise GameError("Jugador inválido.")
                await self.run(services.remove_player, target)

            elif action == "skip_judge":
                await self.run(services.skip_judge)

            elif action == "force_judging":
                await self.run(services.force_judging)

            elif action == "claim_host":
                await self.run(services.claim_host)

            elif action == "steal_start":
                target = content.get("player")
                if type(target) is not int:
                    raise GameError("Robo inválido.")
                info = await self.run(services.steal_start, target)
                await self.channel_layer.group_send(self.group, {
                    "type": "notice.message", "text": f"🦹 {info['thief']} le está robando a {info['victim']}…"})

            elif action == "steal_cancel":
                await self.run(services.steal_cancel)

            elif action == "steal":
                target, slot = content.get("player"), content.get("slot")
                if type(target) is not int or type(slot) is not int:
                    raise GameError("Robo inválido.")
                info = await self.run(services.steal_card, target, slot)
                # Aviso para toda la sala: se sabe quién robó y a quién, nunca qué carta
                await self.channel_layer.group_send(self.group, {
                    "type": "notice.message",
                    "text": f"🦹 {info['thief']} le robó una carta a {info['victim']}"})

            elif action == "avatar":
                emoji = content.get("emoji")
                if not isinstance(emoji, str):
                    raise GameError("Personaje inválido.")
                await self.run(services.set_avatar, emoji)

            elif action == "phrase":
                text = content.get("text")
                if not isinstance(text, str):
                    raise GameError("Frase inválida.")
                await self.run(services.set_phrase, text)

            elif action == "myopic":
                target = content.get("player")
                if type(target) is not int:
                    raise GameError("Jugador inválido.")
                info = await self.run(services.cast_myopic, target)
                await self.channel_layer.group_send(self.group, {
                    "type": "notice.message",
                    "text": f"👓 {info['by']} le nubló la vista a {info['victim']}"})

            elif action == "vote":
                token = content.get("submission")
                if type(token) is not int:
                    raise GameError("Jugada inválida.")
                await self.run(services.vote, token)

            elif action == "close_vote":
                await self.run(services.close_vote)

            elif action == "settings":
                values = content.get("values")
                if not isinstance(values, dict):
                    raise GameError("Ajustes inválidos.")
                clean = {}
                for key in ("points_to_win", "rerolls", "golden", "golden_double", "vote_chance", "steals", "blind_chance", "versus_chance", "myopic"):
                    if key in values:
                        clean[key] = values[key]  # el tipo y el rango los valida el servicio
                await self.run(services.update_settings, clean)

            elif action == "add_deck":
                deck_id, code = content.get("deck"), content.get("code")
                if type(deck_id) is int:
                    await self.run(services.add_deck, deck_id, None, self.uploader_token)
                elif isinstance(code, str) and 4 <= len(code.strip()) <= 12:
                    await self.run(services.add_deck, None, code, self.uploader_token)
                else:
                    raise GameError("Elegí un mazo de la lista o escribí un código válido.")

            elif action == "remove_deck":
                deck_id = content.get("deck")
                if type(deck_id) is not int:
                    raise GameError("Mazo inválido.")
                await self.run(services.remove_deck, deck_id)

            else:
                return
        except GameError as e:
            # El error va solo a quien lo causó
            await self.send_json({"type": "error", "message": str(e)})
            return
        except ObjectDoesNotExist:
            await self.close(code=4404)  # la partida o el jugador ya no existen
            return

        await self.broadcast()

    # Evento de grupo: cada conexión arma SU estado y se lo manda a SU cliente
    async def state_refresh(self, event):
        state = await self.run(services.snapshot)
        if state is None:  # fue expulsado, salió, o la sala se borró
            await self.close(code=4404)
            return
        await self.send_json(state)

    # ---- chat (efímero: no se guarda en la base) ----

    async def handle_chat(self, text):
        if not isinstance(text, str):
            return
        text = " ".join(text.split())[:200]
        if not text:
            return
        now = time.monotonic()
        last = getattr(self, "last_chat", None)
        if last is not None and now - last < 1:  # máximo 1 mensaje por segundo
            await self.send_json({"type": "error", "message": "Esperá un segundo antes de escribir de nuevo."})
            return
        self.last_chat = now

        nick = await self.run(services.chat_author)
        if nick is None:
            await self.close(code=4404)
            return
        await self.channel_layer.group_send(
            self.group, {"type": "chat.message", "nick": nick, "text": text})

    async def notice_message(self, event):
        await self.send_json({"type": "notice", "text": event["text"]})

    async def chat_message(self, event):
        await self.send_json({"type": "chat", "nick": event["nick"], "text": event["text"]})

    # ---- helpers ----

    async def broadcast(self):
        await self.channel_layer.group_send(self.group, {"type": "state.refresh"})

    def run(self, func, *args):
        return database_sync_to_async(func)(self.game_id, self.player_id, *args)

    @database_sync_to_async
    def get_ids(self):
        session = self.scope["session"]
        token = session.get("player_tokens", {}).get(self.code)
        if not token:
            return None
        player = Player.objects.filter(game__code=self.code, token=token).first()
        if not player:
            return None
        return (player.game_id, player.id, session.get("uploader_token"))