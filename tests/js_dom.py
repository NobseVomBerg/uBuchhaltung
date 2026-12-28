# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Ein kleines DOM für Seitenskripte, die in Node (``vm``, ohne Browser) laufen.

``MINI_DOM_JS`` ist der Quelltext der Attrappe. Eine Prüfumgebung stellt ihn ihrem eigenen Quelltext voran
(``MINI_DOM_JS + HARNESS``) und gibt ``miniPage([...])`` als ``document`` an das Skript:

* Knoten: Elemente und Textknoten mit Eltern; ``createElement``, ``createTextNode``, ``append``, ``appendChild``, ``insertBefore``,
  ``replaceChildren``, ``remove``, ``contains``, ``textContent`` (lesen und setzen), ``className`` und ``classList``,
  ``id``, ``type``, ``disabled``, ``checked``, ``value``, ``style`` (je Eigenschaft), ``dataset``, ``setAttribute``,
  ``getAttribute``, ``hasAttribute``, ``removeAttribute``.
* Suche: ``getElementById`` und ``querySelectorAll``/``querySelector`` über den Baum unter ``body`` (ein abgehängter
  Knoten wird nicht gefunden, wie im Browser), ``closest`` und ``matches``. Selektoren: Tag, ``#id``, ``.klasse``,
  ``[attribut]``, ``[attribut="wert"]``, ``[attribut=wert]``, ``[attribut^="anfang"]`` (Wert ohne Leerzeichen und Komma), ``:not(…)``, ``:disabled``, ``:checked``, ``:first-child``,
  Nachfahren (Leerzeichen) und Listen (Komma).
* Ausgabe: ``toHTML(knoten)`` und ``innerHTML`` zum Lesen. Text steht mit ``&``, ``<``, ``>`` maskiert, Attribute
  zusätzlich mit ``"``; Attribute stehen in der Reihenfolge, in der sie gesetzt wurden, ``style`` als
  ``display:none``, ``checked``/``disabled`` ohne Wert.
* Ereignisse: ``document.fire(typ, ziel)`` ruft die Hörer vom Ziel über die Eltern bis zu ``document`` auf.
* Streng: Markup setzen (``innerHTML =``, ``outerHTML =``, ``insertAdjacentHTML``) wirft, ebenso ein Selektor, den die
  Attrappe nicht liest (andere Kombinatoren, weitere Pseudoklassen), und ein Aufruf, den sie nicht kennt, ist ein
  ``TypeError`` – ein Test merkt es, statt dass etwas still nichts tut.

``tagNames(knoten)`` nennt die Tags unter einem Knoten (sortiert, ohne Wiederholung) und ``descendants()`` liefert die
Elemente darunter in Dokumentreihenfolge.
"""

MINI_DOM_JS = r"""
// ── kleines DOM (tests/js_dom.py) ──────────────────────────────────────────────────────────────────────────────────
const VOID_TAGS = new Set(['area', 'br', 'col', 'hr', 'img', 'input', 'link', 'meta']);
const BOOLEAN_ATTRIBUTES = new Set(['checked', 'disabled', 'hidden', 'selected']);
const kebab = name => name.replace(/[A-Z]/g, letter => '-' + letter.toLowerCase());
const escapeText = text => String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const escapeAttribute = text => escapeText(text).replace(/"/g, '&quot;');

function detach(node) {
  if (!node.parentNode) return;
  const list = node.parentNode.childNodes;
  list.splice(list.indexOf(node), 1);
  node.parentNode = null;
}

class MiniText {
  constructor(data) { this.nodeType = 3; this.data = String(data); this.parentNode = null; }
  get textContent() { return this.data; }
  set textContent(value) { this.data = String(value); }
  get parentElement() { return this.parentNode; }
  remove() { detach(this); }
}

// Selektoren: Liste von Ketten (Komma), Kette = Compounds von links nach rechts (Leerzeichen = Nachfahre)
function parseCompound(text) {
  const compound = {tag: null, id: null, classes: [], attributes: [], pseudos: []};
  let rest = text, found;
  if ((found = /^[a-zA-Z][\w-]*/.exec(rest))) { compound.tag = found[0].toLowerCase(); rest = rest.slice(found[0].length); }
  while (rest) {
    if ((found = /^#([\w-]+)/.exec(rest))) compound.id = found[1];
    else if ((found = /^\.([\w-]+)/.exec(rest))) compound.classes.push(found[1]);
    else if ((found = /^\[([\w-]+)(?:(\^?)=(?:"([^"\]]*)"|'([^'\]]*)'|([\w-]+)))?\]/.exec(rest))) compound.attributes.push([found[1], found[3] ?? found[4] ?? found[5], found[2] === '^']);
    else if ((found = /^:not\(([^()]*)\)/.exec(rest))) compound.pseudos.push({not: parseCompound(found[1])});
    else if ((found = /^:(disabled|checked|first-child)/.exec(rest))) compound.pseudos.push(found[1]);
    else throw new Error('Selektor nicht unterstützt: ' + text);
    rest = rest.slice(found[0].length);
  }
  return compound;
}
function parseSelector(selector) {
  return String(selector).split(',').map(part => part.trim().split(/\s+/).map(parseCompound));
}
function matchesCompound(element, compound) {
  if (compound.tag && element.localName !== compound.tag) return false;
  if (compound.id !== null && element.id !== compound.id) return false;
  if (!compound.classes.every(name => element.classList.contains(name))) return false;
  if (!compound.attributes.every(([name, value, start]) => element.hasAttribute(name)
    && (value === undefined || (start ? element.getAttribute(name).startsWith(value) : element.getAttribute(name) === value)))) return false;
  const states = {disabled: () => element.disabled, checked: () => element.checked, 'first-child': () => element.parentElement !== null && element.parentElement.children[0] === element};
  return compound.pseudos.every(pseudo => typeof pseudo === 'string' ? states[pseudo]() : !matchesCompound(element, pseudo.not));
}
function matchesChain(element, chain) {
  if (!matchesCompound(element, chain[chain.length - 1])) return false;
  let left = chain.length - 2;
  for (let ancestor = element.parentElement; ancestor && left >= 0; ancestor = ancestor.parentElement) {
    if (matchesCompound(ancestor, chain[left])) left--;
  }
  return left < 0;
}
const matchesSelector = (element, selector) => parseSelector(selector).some(chain => matchesChain(element, chain));

class MiniElement {
  constructor(tag) {
    this.nodeType = 1;
    this.localName = String(tag).toLowerCase();
    this.tagName = this.localName.toUpperCase();
    this.parentNode = null;
    this.childNodes = [];
    this.attrs = new Map();
    this.checked = false;
    this.value = '';
    this.listeners = {};
    this.styles = {};
    this.style = new Proxy(this.styles, {get: (target, key) => (key in target ? target[key] : ''),
                                         set: (target, key, value) => { target[key] = String(value); return true; }});
    this.dataset = new Proxy({}, {
      get: (_, key) => (typeof key === 'string' && this.attrs.has('data-' + kebab(key)) ? this.attrs.get('data-' + kebab(key)) : undefined),
      set: (_, key, value) => { this.attrs.set('data-' + kebab(key), String(value)); return true; },
    });
    const names = () => (this.attrs.get('class') || '').split(/\s+/).filter(Boolean);
    const store = list => this.attrs.set('class', list.join(' '));
    this.classList = {
      contains: name => names().includes(name),
      add: (...added) => store([...new Set([...names(), ...added])]),
      remove: (...removed) => store(names().filter(name => !removed.includes(name))),
      toggle: (name, force) => {
        const on = force === undefined ? !names().includes(name) : !!force;
        store(on ? [...new Set([...names(), name])] : names().filter(other => other !== name));
        return on;
      },
    };
  }
  get id() { return this.attrs.get('id') || ''; }
  set id(value) { this.attrs.set('id', String(value)); }
  get className() { return this.attrs.get('class') || ''; }
  set className(value) { this.attrs.set('class', String(value)); }
  get type() { return this.attrs.get('type') || ''; }
  set type(value) { this.attrs.set('type', String(value)); }
  get disabled() { return this.attrs.has('disabled'); }
  set disabled(value) { if (value) this.attrs.set('disabled', ''); else this.attrs.delete('disabled'); }
  get parentElement() { return this.parentNode && this.parentNode.nodeType === 1 ? this.parentNode : null; }
  get children() { return this.childNodes.filter(node => node.nodeType === 1); }
  get textContent() { return this.childNodes.map(node => node.textContent).join(''); }
  set textContent(value) {
    this.replaceChildren(...(value === null || value === undefined || value === '' ? [] : [String(value)]));
  }
  get innerHTML() { return this.childNodes.map(toHTML).join(''); }
  set innerHTML(value) { throw new Error('innerHTML wurde gesetzt'); }
  get outerHTML() { return toHTML(this); }
  set outerHTML(value) { throw new Error('outerHTML wurde gesetzt'); }
  insertAdjacentHTML() { throw new Error('insertAdjacentHTML wurde aufgerufen'); }

  setAttribute(name, value) { this.attrs.set(name, String(value)); }
  getAttribute(name) { return this.attrs.has(name) ? this.attrs.get(name) : null; }
  hasAttribute(name) { return this.attrs.has(name); }
  removeAttribute(name) { this.attrs.delete(name); }

  append(...nodes) {
    for (const node of nodes) {
      const child = node instanceof MiniElement || node instanceof MiniText ? node : new MiniText(node);
      detach(child);
      child.parentNode = this;
      this.childNodes.push(child);
    }
  }
  appendChild(node) { this.append(node); return node; }
  insertBefore(node, reference) {
    this.append(node);
    if (reference) this.childNodes.splice(this.childNodes.indexOf(reference), 0, this.childNodes.pop());
    return node;
  }
  replaceChildren(...nodes) {
    this.childNodes.splice(0).forEach(child => { child.parentNode = null; });
    this.append(...nodes);
  }
  remove() { detach(this); }
  contains(node) { for (let at = node; at; at = at.parentNode) if (at === this) return true; return false; }

  * descendants() {
    for (const child of this.childNodes) {
      if (child.nodeType !== 1) continue;
      yield child;
      yield* child.descendants();
    }
  }
  matches(selector) { return matchesSelector(this, selector); }
  closest(selector) {
    for (let at = this; at; at = at.parentElement) if (at.matches(selector)) return at;
    return null;
  }
  querySelectorAll(selector) { return [...this.descendants()].filter(node => node.matches(selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  addEventListener(type, listener) { (this.listeners[type] = this.listeners[type] || []).push(listener); }
}

function toHTML(node) {
  if (node.nodeType === 3) return escapeText(node.data);
  const attributes = [...node.attrs].map(([name, value]) => (BOOLEAN_ATTRIBUTES.has(name) ? name : name + '="' + escapeAttribute(value) + '"'));
  if (node.checked && !node.attrs.has('checked')) attributes.push('checked');
  const style = Object.entries(node.styles).filter(([, value]) => value !== '').map(([name, value]) => kebab(name) + ':' + value).join(';');
  if (style) attributes.push('style="' + escapeAttribute(style) + '"');
  const open = '<' + node.localName + attributes.map(attribute => ' ' + attribute).join('') + '>';
  return VOID_TAGS.has(node.localName) ? open : open + node.childNodes.map(toHTML).join('') + '</' + node.localName + '>';
}

class MiniDocument {
  constructor() { this.nodeType = 9; this.listeners = {}; this.body = new MiniElement('body'); }
  createElement(tag) { return new MiniElement(tag); }
  createTextNode(text) { return new MiniText(text); }
  getElementById(id) {
    for (const node of this.body.descendants()) if (node.id === id) return node;
    return null;
  }
  querySelectorAll(selector) { return this.body.querySelectorAll(selector); }
  querySelector(selector) { return this.body.querySelector(selector); }
  addEventListener(type, listener) { (this.listeners[type] = this.listeners[type] || []).push(listener); }
  // Ein Ereignis steigt vom Ziel über die Eltern bis zum Dokument auf; stopPropagation hält es nach dem laufenden Knoten an.
  fire(type, target, extra = {}) {
    const event = Object.assign({type, target, defaultPrevented: false, stopped: false,
                                 preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.stopped = true; }}, extra);
    const path = [];
    for (let at = target; at; at = at.parentNode) path.push(at);
    path.push(this);
    for (const holder of path) {
      for (const listener of (holder.listeners && holder.listeners[type]) || []) listener(event);
      if (event.stopped) break;
    }
    return event;
  }
}

// Eine Seite mit leeren Behältern <div id="…"> unter body
function miniPage(ids) {
  const document = new MiniDocument();
  for (const id of ids) {
    const holder = document.createElement('div');
    holder.id = id;
    document.body.append(holder);
  }
  return document;
}
const tagNames = node => [...new Set([...node.descendants()].map(element => element.localName))].sort();
"""
