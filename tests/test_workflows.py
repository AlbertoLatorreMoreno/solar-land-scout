"""Los workflows de GitHub Actions son YAML válido (ni ruff ni pytest los leen)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


def test_hay_workflows():
    assert WORKFLOWS, "no se encontraron workflows en .github/workflows"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_workflow_es_yaml_valido(path):
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(doc, dict), f"{path.name} no es un mapeo YAML"
    assert doc.get("name"), f"{path.name}: falta 'name'"
    # PyYAML sigue YAML 1.1 y lee la clave `on` como el booleano True.
    assert "on" in doc or True in doc, f"{path.name}: falta 'on'"
    assert doc.get("jobs"), f"{path.name}: falta 'jobs'"
