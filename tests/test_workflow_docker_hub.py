# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 unsix IT Engineering
# Kommerzielle Lizenz ohne AGPL-Pflichten verfügbar – Kontakt: office@unsix.com
"""Der Workflow für Image und Release veröffentlicht zusätzlich auf Docker Hub – aber nur, wenn es eingerichtet ist.

Die Community Applications von Unraid zeigen als Download-Zahl die Pulls des Docker-Hub-Repositorys; ein Image nur auf
ghcr.io hat dort keine. Deshalb geht dasselbe Image mit denselben Tags an beide Orte. Ohne die Variable
``DOCKERHUB_USERNAME`` und das Secret ``DOCKERHUB_TOKEN`` (etwa in einem Fork) bleibt es bei ghcr.io.

Festgehalten wird hier, was am Workflow leicht verrutscht: dass die Anmeldung und der zweite Image-Name am Prüfschritt
hängen, dass das Token nur in die Anmeldung geht, dass der Benutzername geprüft wird, bevor er Teil eines Image-Namens
wird, und dass ein Start von Hand die Release-Images neu baut, ohne einen zweiten Release anzulegen.
"""
import os
import re
import xml.etree.ElementTree as ElementTree

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


def _workflow():
    return _read(".github", "workflows", "docker-publish.yml")


def _code_lines(text):
    return [line.strip() for line in text.splitlines() if not line.lstrip().startswith("#")]


def test_docker_hub_is_published_to_only_when_it_is_set_up():
    workflow = _workflow()
    assert 'echo "enabled=false" >> "$GITHUB_OUTPUT"' in workflow
    login = workflow[workflow.index("- name: Bei Docker Hub anmelden"):workflow.index("- name: Tags und Labels ableiten")]
    assert "if: steps.hub.outputs.enabled == 'true'" in login
    assert "            name=${{ steps.hub.outputs.image }},enable=${{ steps.hub.outputs.enabled }}\n" in workflow
    # Der Platzhalter des abgeschalteten Falls ist ein Name, den der Metadaten-Schritt annimmt und an den niemand veröffentlicht.
    assert 'echo "image=docker.io/nicht-eingerichtet/ubuchhaltung" >> "$GITHUB_OUTPUT"' in workflow


def test_ghcr_stays_the_first_image_and_both_get_the_same_tags():
    workflow = _workflow()
    meta = workflow[workflow.index("- name: Tags und Labels ableiten"):workflow.index("- name: Bauen und pushen")]
    names = re.findall(r"(?m)^            name=([^,\n]+)", meta)
    assert names == ["ghcr.io/nobsevomberg/ubuchhaltung", "${{ steps.hub.outputs.image }}"]
    assert 'echo "image=docker.io/$HUB_USER/ubuchhaltung" >> "$GITHUB_OUTPUT"' in workflow
    assert meta.count("images:") == 1 and meta.count("tags:") == 1          # eine Tag-Liste für beide Orte


def test_only_one_half_of_the_setup_fails_the_run():
    """Nur der Name oder nur das Token: Der Lauf bricht ab, statt still nur nach ghcr.io zu veröffentlichen."""
    workflow = _workflow()
    step = workflow[workflow.index("- name: Docker Hub eingerichtet?"):workflow.index("- name: Buildx einrichten")]
    half = step.index('if [ -z "$HUB_USER" ] || [ "$HUB_TOKEN_SET" != "true" ]; then')
    assert "exit 1" in step[half:half + 300]
    assert step.index('if [ -z "$HUB_USER" ] && [ "$HUB_TOKEN_SET" != "true" ]; then') < half


def test_the_docker_hub_token_reaches_nothing_but_the_login():
    """Das Secret steht zweimal da: als Ja/Nein für die Prüfung und als Passwort der Anmelde-Action – nie in einer Shell-Zeile."""
    lines = _code_lines(_workflow())
    assert [line for line in lines if "DOCKERHUB_TOKEN" in line and "secrets." in line] == [
        "HUB_TOKEN_SET: ${{ secrets.DOCKERHUB_TOKEN != '' }}", "password: ${{ secrets.DOCKERHUB_TOKEN }}"]
    assert [line for line in lines if "vars." in line] == [
        "HUB_USER: ${{ vars.DOCKERHUB_USERNAME }}", "username: ${{ vars.DOCKERHUB_USERNAME }}"]
    step = _workflow()
    step = step[step.index("- name: Docker Hub eingerichtet?"):step.index("- name: Buildx einrichten")]
    assert "${{" not in step[step.index("        run: |"):]


@pytest.mark.parametrize("name, accepted", [
    ("nobsevomberg", True), ("user1234", True), ("abcd", True),
    ("abc", False), ("Nobse", False), ("user/other", False), ("user name", False), ("user;id", False),
    ("user-name", False), ("a" * 31, False), ("", False), ("$(id)", False), ("user\nx", False)])
def test_only_a_docker_hub_user_name_becomes_part_of_an_image_name(name, accepted):
    pattern = re.search(r"""printf '%s' "\$HUB_USER" \| grep -Eq '([^']+)'""", _workflow()).group(1)
    assert pattern.startswith("^") and pattern.endswith("$")
    assert bool(re.fullmatch(pattern[1:-1], name)) is accepted


def test_a_start_by_hand_rebuilds_the_release_images_on_main_only():
    """``workflow_dispatch`` baut die Release-Tags der aktuellen Version neu, nie von einem anderen Branch, und legt für einen
    Tag, den es schon gibt, keinen zweiten Release an."""
    workflow = _workflow()
    assert re.search(r"(?m)^  workflow_dispatch:$", workflow)
    step = workflow[workflow.index("- name: Version und Release-Bedarf ermitteln"):workflow.index("- name: Docker Hub eingerichtet?")]
    guard = step.index('[ "$EVENT" = "workflow_dispatch" ] && [ "$GITHUB_REF" != "refs/heads/main" ]')
    assert guard < step.index("git ls-remote --exit-code --tags origin")
    assert ('TAG="v$APP"; NEW=false\n'
            '            if [ "$EVENT" = "workflow_dispatch" ]; then RELEASE=true; else RELEASE=false; fi') in step
    assert "if: needs.build-and-push.outputs.new == 'true'" in workflow      # der Release hängt weiter an NEW


def test_the_unraid_template_pulls_from_docker_hub():
    """Die Vorlage zieht von Docker Hub, weil Unraid die Pulls von dort als Download-Zahl zeigt; README und Betriebsdoku
    nennen denselben Namen, die Betriebsdoku zusätzlich den zweiten Ort."""
    root = ElementTree.parse(os.path.join(ROOT, "unraid-template.xml")).getroot()
    assert root.findtext("Repository") == "nobsevomberg/ubuchhaltung:latest"
    assert root.findtext("Registry") == "https://hub.docker.com/r/nobsevomberg/ubuchhaltung"
    assert "docker run --rm -p 2824:2824 -e UBUCHHALTUNG_DEMO=1 nobsevomberg/ubuchhaltung:latest" in _read("README.md")
    deployment = _read("DEPLOYMENT.md")
    assert "Repository `nobsevomberg/ubuchhaltung:latest`" in deployment
    assert "ghcr.io/nobsevomberg/ubuchhaltung:latest" in deployment


RAW = "https://raw.githubusercontent.com/NobseVomBerg/uBuchhaltung/main/"


def _templates():
    """Alle Unraid-Vorlagen des Repos: die eigene im Stamm und die weiterer Projekte unter ``templates/``."""
    found = ["unraid-template.xml"]
    folder = os.path.join(ROOT, "templates")
    found += sorted("templates/" + name for name in os.listdir(folder) if name.endswith(".xml"))
    return found


def test_the_repository_holds_the_templates_of_both_apps():
    assert _templates() == ["unraid-template.xml", "templates/uimmo.xml"]


@pytest.mark.parametrize("path", ["unraid-template.xml", "templates/uimmo.xml"])
def test_every_unraid_template_has_what_community_applications_checks(path):
    """Name, Image, Kurztext, Support- und Projektadresse, ein Bild von GitHub – und ab der zweiten Vorlage die eigene Rohadresse."""
    root = ElementTree.parse(os.path.join(ROOT, *path.split("/"))).getroot()
    assert root.tag == "Container"
    for tag in ("Name", "Repository", "Overview", "Category", "Support", "Project", "WebUI"):
        assert (root.findtext(tag) or "").strip(), tag
    assert root.findtext("Icon").startswith("https://raw.githubusercontent.com/NobseVomBerg/")
    if path != "unraid-template.xml":
        assert root.findtext("TemplateURL") == RAW + path


def test_the_uimmo_template_starts_the_uimmo_image():
    """Die Vorlage unter ``templates/`` gehört zu uImmo: dessen Image von Docker Hub, dessen Port und Datenordner."""
    root = ElementTree.parse(os.path.join(ROOT, "templates", "uimmo.xml")).getroot()
    assert root.findtext("Name") == "uImmo"
    assert root.findtext("Repository") == "nobsevomberg/uimmo:latest"
    assert root.findtext("Project") == "https://github.com/NobseVomBerg/uImmo"
    configs = {config.get("Type"): config for config in root.findall("Config")}
    assert (configs["Port"].get("Target"), configs["Path"].get("Target")) == ("8090", "/data")
    assert root.findtext("WebUI") == "http://[IP]:[PORT:8090]"


def test_the_repository_profile_names_both_apps():
    """``ca_profile.xml`` liegt im Stamm, hat einen nicht leeren Kurztext und nennt jede App des Repos."""
    profile = ElementTree.parse(os.path.join(ROOT, "ca_profile.xml")).getroot().findtext("Profile") or ""
    assert "uBuchhaltung" in profile and "uImmo" in profile
