#!/usr/bin/env python3
"""Faux moteur d'IA pour les tests (aucun appel réseau, aucun quota consommé).

Lit le prompt sur l'entrée standard et exécute l'étape n° k du plan JSON pointé par
FAKE_PLAN (k = nombre d'appels précédents). Étape : {"write": {chemin: contenu},
"stdout": "...", "exit": 0}. Les chemins relatifs sont résolus depuis le dossier courant.
Chaque prompt reçu est sauvegardé dans <FAKE_PLAN>.prompt<k>.
FAKE_IO=stream-json imite Gemini CLI (agy) : prompt en NDJSON, réponse dans un événement « result ».
"""
import json
import os
import pathlib
import sys

plan_path = pathlib.Path(os.environ["FAKE_PLAN"])
counter = plan_path.with_suffix(".count")
k = int(counter.read_text()) if counter.exists() else 0
counter.write_text(str(k + 1))
prompt = sys.stdin.read()
stream = os.environ.get("FAKE_IO") == "stream-json"
if stream:
    msg = json.loads(prompt.splitlines()[0])
    assert msg["event"] == "user", msg
    prompt = msg["message"]["content"]
plan_path.with_name(plan_path.name + f".prompt{k}").write_text(prompt)
plan = json.loads(plan_path.read_text())
step = plan[min(k, len(plan) - 1)]
for rel, content in (step.get("write") or {}).items():
    p = pathlib.Path(rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
out = step.get("stdout", "travail effectué")
if stream:
    print(json.dumps({"event": "init", "session": "fake"}))
    if step.get("exit", 0) == 0:
        print(json.dumps({"event": "result", "result": {"response": out}}))
    else:
        print(json.dumps({"event": "result", "result": {"error": out}}))
else:
    print(out)
sys.exit(step.get("exit", 0))
