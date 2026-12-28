"""
Opções TÉCNICAS da malha da texturização, globais do aplicativo (sem Qt).

Antes ficavam na janela Texturizar, por projeto; agora vivem em Configurações Globais > Texturização, porque quase
ninguém as troca de uma textura para outra. Valem para TODOS os projetos.

Como chegam ao motor: o aplicativo chama `configure(...)` ao carregar/mudar as configurações. O valor vai também para a
variável de ambiente UCD_TEX_OPTS, assim o processo auxiliar (geração 3D em subprocesso) herda, como na memória
(texture_engine/memory.py). Se `configure` nunca foi chamado (testes, servidor, scripts), NADA é sobreposto e valem os
valores do próprio projeto, que continuam gravados no .ucdproj por compatibilidade.
"""

import json
import os

_ENV = "UCD_TEX_OPTS"
_ENV_NORMALS = "UCD_TEX_FIX_NORMALS"      # 0_28_17: "1" = corrigir normais na texturização (padrão: desligado)

# campo de AppSettings -> chave em texture.settings do projeto
FIELD_TO_KEY = {
    "texture_geodesic": "geodesic_displacement",
    "texture_seam_blend": "seam_blend",
    "texture_isolate_areas": "isolate_areas",
    "texture_surface_mapping": "surface_mapping",
}
KEYS = tuple(FIELD_TO_KEY.values())


def configure(settings=None, **values):
    """`settings` = AppSettings (lê os campos texture_*) ou passe chave=valor (nomes de KEYS). Sem argumentos = limpa."""

    if settings is not None:
        os.environ[_ENV_NORMALS] = "1" if bool(getattr(settings, "texture_fix_normals_always", False)) else "0"
    elif "fix_normals_always" in values:
        os.environ[_ENV_NORMALS] = "1" if values["fix_normals_always"] else "0"
    else:
        os.environ.pop(_ENV_NORMALS, None)
    chosen = {}
    if settings is not None:
        for field, key in FIELD_TO_KEY.items():
            chosen[key] = bool(getattr(settings, field, True))
    for key, value in values.items():
        if key in KEYS:
            chosen[key] = bool(value)
    if chosen:
        os.environ[_ENV] = json.dumps(chosen, sort_keys=True)
    else:
        os.environ.pop(_ENV, None)


def fix_normals_always():
    """
    0_28_17: True se "Ativar sempre correções de normais" (Configurações Globais) está ligado. Padrão DESLIGADO, também
    quando `configure` nunca foi chamado (testes, scripts): a texturização não corrige a orientação das normais.
    É a ÚNICA chave dessa etapa (a antiga caixa "Recalcular normais" da exportação deixou de valer para a texturização).
    """
    return os.environ.get(_ENV_NORMALS, "0") == "1"


def current():
    """{chave: bool} configurado pelo aplicativo, ou {} se nunca configurado."""

    raw = os.environ.get(_ENV)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return {k: bool(v) for k, v in data.items() if k in KEYS} if isinstance(data, dict) else {}


def overlay(settings):
    """Cópia de `settings` (dict do projeto) com as opções globais por cima. Sem configuração global = igual ao projeto."""

    result = dict(settings or {})
    result.update(current())
    return result


def option(key, project_settings=None, default=True):
    """Valor efetivo de uma opção: global se configurado; senão o do projeto; senão o padrão."""

    global_values = current()
    if key in global_values:
        return global_values[key]
    if project_settings and key in project_settings:
        return bool(project_settings[key])
    return default
