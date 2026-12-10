"""
Herramientas para correr los flowgraphs .grc del proyecto sin interfaz grafica.

La idea es NO reescribir el transceptor: se toma el .grc tal como esta en el
repo, se le quitan los sinks de Qt (y los bloques que solo alimentaban a esos
sinks), se fijan los valores de las variables que se barren (bps, noise_amp,
cfo, ...) y se genera el Python con grcc. Despues el testbench agrega sus
propias "puntas de medicion" (vector sinks / message debug) sobre los bloques
reales del diagrama, identificados por su ID en GRC.
"""
import copy
import importlib.util
import os
import shutil
import subprocess
import sys

import yaml

# Python que trae los bindings de GNU Radio (en Ubuntu 24.04 es 3.12)
GR_PYTHON = os.environ.get("GR_PYTHON", sys.executable)

QT_PREFIXES = ("qtgui_",)
# Bloques que se reemplazan por variables comunes al quitar la GUI
QT_VARIABLES = ("variable_qtgui_range", "variable_qtgui_chooser",
                "variable_qtgui_check_box", "variable_qtgui_entry",
                "variable_qtgui_push_button", "variable_qtgui_toggle_button_msg")


def cargar_grc(path):
    with open(path) as f:
        return yaml.safe_load(f)


def bloque(d, nombre):
    for b in d["blocks"]:
        if b["name"] == nombre:
            return b
    raise KeyError(f"No existe el bloque '{nombre}' en el .grc")


def _resolver_virtuales(d):
    """Reemplaza virtual_sink/virtual_source por conexiones directas."""
    blocks = {b["name"]: b for b in d["blocks"]}
    sinks = {}   # stream_id -> (src_blk, src_port)
    for c in d["connections"]:
        dst = blocks.get(c[2])
        if dst and dst["id"] == "virtual_sink":
            sinks[dst["parameters"]["stream_id"]] = (c[0], c[1])
    nuevas = []
    for c in d["connections"]:
        src, dst = blocks.get(c[0]), blocks.get(c[2])
        if dst and dst["id"] == "virtual_sink":
            continue
        if src and src["id"] == "virtual_source":
            sid = src["parameters"]["stream_id"]
            s = sinks[sid]
            nuevas.append([s[0], s[1], c[2], c[3]])
        else:
            nuevas.append(c)
    d["connections"] = nuevas
    d["blocks"] = [b for b in d["blocks"] if b["id"] not in ("virtual_sink", "virtual_source")]


def quitar_gui(d, conservar=()):
    """Devuelve una copia del flowgraph sin bloques Qt y con generate_options=no_gui.

    Ademas de los sinks Qt se quitan, en forma iterativa, los bloques cuyas
    salidas quedaron sin conectar (por ejemplo la cadena de BER de la GUI), salvo
    los listados en `conservar`.
    """
    d = copy.deepcopy(d)
    _resolver_virtuales(d)
    for b in d["blocks"]:
        if b["id"] in QT_VARIABLES:
            v = b["parameters"].get("value", b["parameters"].get("start", "0"))
            b["id"] = "variable"
            b["parameters"] = {"comment": "", "value": v}
    d["blocks"] = [b for b in d["blocks"] if not b["id"].startswith(QT_PREFIXES)]
    nombres = {b["name"] for b in d["blocks"]}
    d["connections"] = [c for c in d["connections"] if c[0] in nombres and c[2] in nombres]

    # poda iterativa de bloques "colgados"
    while True:
        con_salida = {c[0] for c in d["connections"]}
        tiene_puertos_out = _bloques_con_salida(d)
        quitar = {n for n in tiene_puertos_out if n not in con_salida and n not in conservar}
        if not quitar:
            break
        d["blocks"] = [b for b in d["blocks"] if b["name"] not in quitar]
        d["connections"] = [c for c in d["connections"] if c[0] not in quitar and c[2] not in quitar]

    # bloques conservados que quedaron sin destino -> null sink (grcc no acepta
    # puertos de salida sueltos). El testbench conecta sus puntas despues.
    con_salida = {c[0] for c in d["connections"]}
    for n in conservar:
        b = next((x for x in d["blocks"] if x["name"] == n), None)
        if b is None or n in con_salida or n not in _bloques_con_salida(d):
            continue
        tipo = b["parameters"].get("type", "byte" if "repack" in b["id"] else "complex")
        ns = {"name": f"null_{n}", "id": "blocks_null_sink",
              "parameters": {"affinity": "", "alias": "", "bus_structure_sink": "[[0,],]",
                             "comment": "", "num_inputs": "1", "type": tipo, "vlen": "1"},
              "states": {"bus_sink": False, "bus_source": False, "bus_structure": None,
                         "coordinate": [0, 0], "rotation": 0, "state": "enabled"}}
        d["blocks"].append(ns)
        d["connections"].append([n, "0", ns["name"], "0"])

    d["options"]["parameters"]["generate_options"] = "no_gui"
    d["options"]["parameters"]["run_options"] = "run"
    return d


# Tipos de bloque que (en estos diagramas) tienen salidas de stream y que, si
# quedan sin conectar, no aportan nada a la medicion.
_TIPOS_CON_SALIDA = (
    "blocks_", "digital_", "analog_", "fec_", "fft_", "interp_fir", "epy_block",
)


def _bloques_con_salida(d):
    sinks_puros = {"blocks_null_sink", "blocks_vector_sink_x", "blocks_file_sink",
                   "blocks_message_debug", "iio_pluto_sink", "digital_packet_headerparser_b"}
    out = set()
    for b in d["blocks"]:
        if b["id"].startswith(_TIPOS_CON_SALIDA) and b["id"] not in sinks_puros:
            if b["id"] == "epy_block":
                continue  # el validador tiene solo puertos de mensaje
            out.add(b["name"])
    return out


def fijar_variable(d, nombre, valor):
    b = bloque(d, nombre)
    if b["id"] not in ("variable",) + QT_VARIABLES:
        raise ValueError(f"'{nombre}' no es una variable")
    b["parameters"]["value"] = str(valor)


def fijar_parametro(d, nombre_bloque, param, valor):
    bloque(d, nombre_bloque)["parameters"][param] = str(valor)


def generar_y_cargar(d, build_dir, nombre_modulo):
    """Guarda el .grc modificado, lo compila con grcc e importa la clase."""
    os.makedirs(build_dir, exist_ok=True)
    d["options"]["parameters"]["id"] = nombre_modulo
    grc_path = os.path.join(build_dir, nombre_modulo + ".grc")
    with open(grc_path, "w") as f:
        yaml.safe_dump(d, f, sort_keys=False, allow_unicode=True)
    grcc = shutil.which("grcc") or "/usr/bin/grcc"
    r = subprocess.run([GR_PYTHON, grcc, "-o", build_dir, grc_path],
                       capture_output=True, text=True)
    py_path = os.path.join(build_dir, nombre_modulo + ".py")
    if r.returncode != 0 or not os.path.exists(py_path):
        raise RuntimeError("grcc fallo:\n" + r.stdout + r.stderr)
    if build_dir not in sys.path:
        sys.path.insert(0, build_dir)
    # recargar siempre (cada corrida cambia variables)
    for m in list(sys.modules):
        if m == nombre_modulo or m.startswith(nombre_modulo + "_"):
            del sys.modules[m]
    spec = importlib.util.spec_from_file_location(nombre_modulo, py_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[nombre_modulo] = mod
    spec.loader.exec_module(mod)
    return mod, getattr(mod, nombre_modulo)


def variables(d, overrides=None):
    """Evalua las variables del .grc (con overrides) y devuelve un dict."""
    import math
    import random
    from gnuradio import digital
    overrides = overrides or {}
    ns = {"math": math, "random": random, "digital": digital}
    pend = {}
    for b in d["blocks"]:
        if b["id"] == "variable" or b["id"] in QT_VARIABLES:
            pend[b["name"]] = str(overrides.get(b["name"], b["parameters"].get("value")))
    vals = {}
    for _ in range(50):
        progreso = False
        for k, expr in list(pend.items()):
            try:
                vals[k] = eval(expr, ns, dict(vals))
                ns[k] = vals[k]
                del pend[k]
                progreso = True
            except NameError:
                pass
        if not pend or not progreso:
            break
    return vals
