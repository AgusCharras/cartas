/* Pantalla de presentación de un duelo (estilo juego de peleas): fondo amarillo con rayos, el rayo negro,
   el "VS" y los dos jugadores con su personaje, su nombre y su frase de duelo.
   VersusIntro.show({ box, a, b, index, total, makeAvatar, seconds, onClose })
     a / b: { name, phrase, me }   makeAvatar(name) -> elemento del personaje   */
(function () {
  var timer = null, current = null;

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  function close() {
    clearTimeout(timer);
    timer = null;
    if (!current) return;
    var o = current;
    current = null;
    o.box.hidden = true;
    o.box.replaceChildren();
    o.box.onclick = null;
    if (o.onClose) o.onClose();
  }

  function side(p, cls, makeAvatar) {
    var s = el("div", "vs-side " + cls);
    var av = el("div", "vs-avatar");
    av.append(makeAvatar(p.name));
    var name = el("div", "vs-name", p.name + (p.me ? " (vos)" : ""));
    var bubble = el("div", "vs-bubble");
    bubble.append(el("span", "vs-quote", "“" + p.phrase + "”"));
    s.append(av, name, bubble);
    return s;
  }

  function show(o) {
    close();
    current = o;
    var box = o.box;
    box.replaceChildren();
    box.hidden = false;
    box.className = "vsintro shake";
    box.onclick = close;

    var rays = el("div", "vs-rays"), dots = el("div", "vs-dots");
    box.append(rays, dots);

    var bolt = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    bolt.setAttribute("class", "vs-bolt");
    bolt.setAttribute("viewBox", "0 0 100 200");
    bolt.setAttribute("preserveAspectRatio", "none");
    var poly = document.createElementNS("http://www.w3.org/2000/svg", "polygon");
    poly.setAttribute("points", "58,0 100,0 66,78 92,78 34,200 48,104 22,104");
    bolt.append(poly);
    box.append(bolt);

    var head = el("div", "vs-head", "⚔️ DUELO" + (o.total > 1 ? " " + (o.index + 1) + " DE " + o.total : ""));
    var stage = el("div", "vs-stage");
    var vs = el("div", "vs-logo");
    vs.append(el("span", "vs-v", "V"), el("span", "vs-s", "S"));
    stage.append(side(o.a, "left", o.makeAvatar), vs, side(o.b, "right", o.makeAvatar));
    var hint = el("div", "vs-hint", "Tocá para saltear");
    box.append(head, stage, hint);

    timer = setTimeout(close, (o.seconds || 6) * 1000);
  }

  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && current) close(); });
  window.VersusIntro = { show: show, close: close, isOpen: function () { return !!current; } };
})();