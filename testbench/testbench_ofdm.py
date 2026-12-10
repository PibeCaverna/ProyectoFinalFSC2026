#!/usr/bin/env python3
"""
Testbench automatico del transceptor OFDM (FSC 2026).

Corre los flowgraphs reales del repo (sin GUI) y mide, para QPSK y 16-QAM:
BER (alineada por numero de paquete), errores, bits comparados, tramas
perdidas/espurias, EVM, y constelaciones antes/despues de ecualizar.

Modos:
  sim      TransceptorSimulado_S&C.grc   (canal simulado: multicamino + CFO + AWGN)
  sdr      Transceptor_SDR.grc           (dos ADALM-Pluto, barrido de atenuacion TX)
  archivo  Transceptor_SDR.grc (solo RX) procesando una captura .c64 guardada

Uso rapido:
  python3 testbench/testbench_ofdm.py sim
  python3 testbench/testbench_ofdm.py sdr --att 10 20 30 40 50
  python3 testbench/testbench_ofdm.py archivo --captura cap.c64 --bps 2

Ver testbench/README.md.
"""
import argparse
import datetime as dt
import json
import math
import os
import subprocess
import sys
import time

import numpy as np

AQUI = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(AQUI)
sys.path.insert(0, AQUI)

import grc_tools as gt          # noqa: E402
import analisis as an           # noqa: E402

GRC_SIM = os.path.join(REPO, "TransceptorSimulado_S&C.grc")
GRC_SDR = os.path.join(REPO, "Transceptor_SDR.grc")
NOMBRE_MOD = {2: "QPSK", 4: "16-QAM"}

# Puntas de medicion: (ID del bloque en GRC, puerto) -> que se mide ahi
PUNTAS = {
    "pre_eq": ("fft_vxx_1", 0),                       # FFT de la rama de payload, antes de ecualizar
    "post_eq": ("digital_ofdm_frame_equalizer_vcvc_0", 0),  # salida del ecualizador simpledfe
    "simbolos": ("digital_ofdm_serializer_vcc_0", 0),  # simbolos de datos (48/simbolo OFDM)
    "bytes": ("blocks_repack_bits_bb_1", 0),           # bytes recuperados
    "trigger": ("digital_ofdm_sync_sc_cfb_0", 1),      # pulsos de deteccion de S&C
}
CONSERVAR = [p[0] for p in PUNTAS.values()] + ["canal_ganancia_rx", "iio_pluto_source_0",
                                               "blocks_multiply_const_vxx_0"]


def git_rev():
    try:
        return subprocess.run(["git", "-C", REPO, "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True).stdout.strip()
    except Exception:
        return "?"


# ==========================================================================
# Construccion del flowgraph a partir del .grc
# ==========================================================================
def preparar_flowgraph(grc_path, overrides, params_bloques, build_dir, nombre):
    d = gt.cargar_grc(grc_path)
    d = gt.quitar_gui(d, conservar=CONSERVAR)
    for k, v in overrides.items():
        gt.fijar_variable(d, k, v)
    for (blk, p), v in params_bloques.items():
        gt.fijar_parametro(d, blk, p, v)
    mod, cls = gt.generar_y_cargar(d, build_dir, nombre)
    return d, mod, cls


def agregar_puntas(tb, gr, blocks):
    sinks = {}
    fftn = tb.fftn
    for nombre, (blk, port) in PUNTAS.items():
        b = getattr(tb, blk)
        if nombre in ("pre_eq", "post_eq"):
            s = blocks.vector_sink_c(fftn, 1 << 20)
        elif nombre == "simbolos":
            s = blocks.vector_sink_c(1, 1 << 20)
        else:
            s = blocks.vector_sink_b(1, 1 << 20)
        tb.connect((b, port), (s, 0))
        sinks[nombre] = s
    # contadores de headers (mensajes)
    sinks["msg_parser"] = blocks.message_debug(True)
    sinks["msg_validador"] = blocks.message_debug(True)
    tb.msg_connect((tb.digital_packet_headerparser_b_0, "header_data"), (sinks["msg_parser"], "store"))
    tb.msg_connect((tb.validador_header, "out"), (sinks["msg_validador"], "store"))
    return sinks


def reemplazar_fuente_tx(tb, blocks, datos, repetir):
    """El TX del .grc manda siempre el mismo payload (payload_ref). Para poder
    alinear por numero de paquete se reemplaza la fuente por la tabla de payloads
    (una trama distinta por cada numero de paquete)."""
    tb.disconnect((tb.blocks_vector_source_x_0, 0), (tb.blocks_stream_to_tagged_stream_0, 0))
    src = blocks.vector_source_b(datos.tolist(), repetir, 1, [])
    tb.connect((src, 0), (tb.blocks_stream_to_tagged_stream_0, 0))
    tb._tb_fuente = src


def correr_hasta_fin(tb, punta_bytes, timeout=600):
    """tb.run() con salvaguarda: si el grafo no termina solo (bloques de mensajes),
    se lo detiene cuando la salida deja de crecer."""
    tb.start()
    t0 = time.time()
    ultimo, quieto = -1, 0
    while True:
        time.sleep(0.25)
        n = len(punta_bytes.data())
        if n == ultimo:
            quieto += 1
        else:
            quieto = 0
        ultimo = n
        fuente = tb._tb_fuente
        if quieto >= 8 or time.time() - t0 > timeout:
            break
    tb.stop()
    tb.wait()


def extraer_tramas(sinks, vals):
    """Recorta las puntas en tramas usando las etiquetas que pone el demux."""
    import pmt
    fftn, nsym = vals["fftn"], vals["n_ofdm_sym"]
    paq = vals["paqueten"]
    # numero de paquete de cada trama: etiqueta en la salida del ecualizador
    pk = an.tags_por_clave(sinks["post_eq"].tags(), "packet_num")
    nums = np.array([v for _, v in pk], dtype=np.int64)
    pre = np.array(sinks["pre_eq"].data(), dtype=np.complex64).reshape(-1, fftn)
    post = np.array(sinks["post_eq"].data(), dtype=np.complex64).reshape(-1, fftn)
    by = np.array(sinks["bytes"].data(), dtype=np.uint8)
    sim = np.array(sinks["simbolos"].data(), dtype=np.complex64)
    n = min(len(nums), len(pre) // nsym, len(post) // nsym, len(by) // paq,
            len(sim) // (nsym * len(vals["dato_idx"])))
    # chequeo: las etiquetas tienen que caer cada nsym vectores
    offs = np.array([o for o, _ in pk][:n])
    assert np.all(offs == np.arange(n) * nsym), "tramas desalineadas en la punta post_eq"
    return dict(
        nums=nums[:n],
        pre=pre[: n * nsym].reshape(n, nsym, fftn),
        post=post[: n * nsym].reshape(n, nsym, fftn),
        bytes=by[: n * paq].reshape(n, paq),
        simbolos=sim[: n * nsym * len(vals["dato_idx"])].reshape(n, nsym, len(vals["dato_idx"])),
        triggers=int(np.count_nonzero(np.array(sinks["trigger"].data(), dtype=np.uint8))),
        headers_parser=len([m for m in _msgs(sinks["msg_parser"])]),
        headers_f=len([m for m in _msgs(sinks["msg_parser"]) if not pmt.is_dict(m)]),
        headers_validos=len([m for m in _msgs(sinks["msg_validador"]) if pmt.is_dict(m)]),
    )


def _msgs(dbg):
    return [dbg.get_message(i) for i in range(dbg.num_messages())]


def simbolos_referencia(tabla, nums, vals, payload_fijo=None):
    """Puntos de constelacion transmitidos en cada trama (n, nsym, 48)."""
    bps = vals["bps"]
    pts = np.array(vals["const_pts"], dtype=np.complex64)
    ref_bytes = payload_fijo[None, :].repeat(len(nums), 0) if payload_fijo is not None \
        else tabla[an.desenrollar(nums) % tabla.shape[0]]
    idx = an.bytes_a_simbolos(ref_bytes, bps)
    return pts[idx].reshape(len(nums), vals["n_ofdm_sym"], len(vals["dato_idx"]))


def metricas_trama(tr, vals, tabla, n_tx, payload_fijo=None):
    res = an.calcular_ber(tr["bytes"], tr["nums"], tabla, n_tx=n_tx, payload_fijo=payload_fijo)
    if len(tr["nums"]):
        ok = (an.desenrollar(tr["nums"]) < n_tx) if n_tx else np.ones(len(tr["nums"]), bool)
        ref = simbolos_referencia(tabla, tr["nums"][ok], vals, payload_fijo)
        rx = tr["simbolos"][ok]
        res["evm_pct"] = an.evm_data_aided(rx.ravel(), ref.ravel())
        res["evm_decision_pct"] = an.evm_decision(rx.ravel(), np.array(vals["const_pts"]))
        res["snr_evm_db"] = -20 * math.log10(res["evm_pct"] / 100)
    else:
        res.update(evm_pct=float("nan"), evm_decision_pct=float("nan"), snr_evm_db=float("nan"))
    res.update(triggers_sc=tr["triggers"], headers_parseados=tr["headers_parser"],
               headers_crc_fallido=tr["headers_f"], headers_validos=tr["headers_validos"])
    return res


# ==========================================================================
# Modo simulacion
# ==========================================================================
def potencia_rx_sin_ruido(vals, tx_scale_ref, taps):
    """No se usa: la potencia se calibra corriendo el canal sin ruido."""
    raise NotImplementedError


def correr_sim(bps, noise_amp, cfo, n_tramas, build_dir, semilla_ruido, tabla_semilla=2026,
               extra_overrides=None, guardar_rx=None, params_bloques=None, hook=None):
    from gnuradio import gr, blocks  # noqa: F401
    ov = {"bps": bps, "noise_amp": repr(float(noise_amp)), "cfo": repr(float(cfo))}
    ov.update(extra_overrides or {})
    pb = {("canal_ruido", "seed"): int(semilla_ruido)}
    pb.update(params_bloques or {})
    d, mod, cls = preparar_flowgraph(GRC_SIM, ov, pb, build_dir, f"tb_sim_bps{bps}")
    vals = gt.variables(gt.cargar_grc(GRC_SIM), ov)
    tabla = an.tabla_payloads(vals["paqueten"], semilla=tabla_semilla)

    tb = cls()
    # sin throttle: el limite de 1 MS/s solo hace falta para la GUI
    tb.disconnect((tb.blocks_multiply_const_vxx_0, 0), (tb.blocks_throttle_0, 0))
    tb.disconnect((tb.blocks_throttle_0, 0), (tb.canal_sin_tags, 0))
    tb.connect((tb.blocks_multiply_const_vxx_0, 0), (tb.canal_sin_tags, 0))
    # n_tramas que cuentan + 3 de "cola" (quedan atrapadas en los retardos del canal y del RX)
    filas = np.arange(n_tramas + 3) % tabla.shape[0]
    reemplazar_fuente_tx(tb, blocks, tabla[filas].ravel(), repetir=False)
    sinks = agregar_puntas(tb, gr, blocks)
    if hook:
        hook(tb)
    # potencia de la senal a la entrada del sumador de ruido (para Eb/N0)
    p_sink = blocks.vector_sink_c(1, 1 << 22)
    tb.connect((tb.canal_cfo, 0), (p_sink, 0))
    rx_sink = None
    if guardar_rx:
        rx_sink = blocks.file_sink(gr.sizeof_gr_complex, guardar_rx, False)
        tb.connect((tb.canal_ganancia_rx, 0), (rx_sink, 0))

    t0 = time.time()
    correr_hasta_fin(tb, sinks["bytes"])
    dur = time.time() - t0
    x = np.array(p_sink.data(), dtype=np.complex64)
    ini = int(vals["retardo_inicio"])
    ps = float(np.mean(np.abs(x[ini: ini + n_tramas * 11 * 80]) ** 2))
    tr = extraer_tramas(sinks, vals)
    res = metricas_trama(tr, vals, tabla, n_tx=n_tramas)
    sigma2 = float(noise_amp) ** 2
    nus, fftn = len(vals["dato_idx"]) + len(vals["piloto_idx"]), vals["fftn"]
    esn0 = ps * fftn / (nus * sigma2) if sigma2 > 0 else float("inf")
    res.update(
        modulacion=NOMBRE_MOD[bps], bps=bps, noise_amp=float(noise_amp), cfo_hz=float(cfo),
        p_senal=ps, snr_tiempo_db=10 * math.log10(ps / sigma2) if sigma2 else float("inf"),
        esn0_db=10 * math.log10(esn0) if sigma2 else float("inf"),
        ebn0_db=10 * math.log10(esn0 / bps) if sigma2 else float("inf"),
        n_tramas_tx=n_tramas, semilla_ruido=int(semilla_ruido), duracion_s=round(dur, 2),
    )
    return res, tr, vals, tabla


def noise_amp_para_ebn0(ebn0_db, ps, vals, bps):
    nus = len(vals["dato_idx"]) + len(vals["piloto_idx"])
    esn0 = bps * 10 ** (ebn0_db / 10)
    return math.sqrt(ps * vals["fftn"] / (nus * esn0))


# ==========================================================================
# Modo SDR / archivo (Transceptor_SDR.grc)
# ==========================================================================
class _FuenteArchivo:
    """Reemplazo de iio.fmcomms2_source_fc32 para procesar una captura."""
    def __init__(self, path):
        from gnuradio import gr, blocks
        self.blk = blocks.file_source(gr.sizeof_gr_complex, path, False, 0, 0)

    def __getattr__(self, k):
        if k.startswith("set_"):
            return lambda *a, **kw: None
        return getattr(self.blk, k)


def _iio_falso(path):
    from gnuradio import blocks, gr

    class IioFalso:
        @staticmethod
        def fmcomms2_source_fc32(*a, **kw):
            return _Envoltura(blocks.file_source(gr.sizeof_gr_complex, path, False, 0, 0))

        @staticmethod
        def fmcomms2_sink_fc32(*a, **kw):
            return _Envoltura(blocks.null_sink(gr.sizeof_gr_complex))

        @staticmethod
        def get_pluto_uri():
            return ""
    return IioFalso


class _Envoltura:
    def __init__(self, blk):
        object.__setattr__(self, "_blk", blk)

    def __getattr__(self, k):
        if k.startswith("set_"):
            return lambda *a, **kw: None
        return getattr(self._blk, k)

    def to_basic_block(self):
        return self._blk.to_basic_block()


def correr_sdr_punto(bps, att_tx, gain_rx_db, duracion, build_dir, captura_path,
                     archivo_entrada=None, payload_fijo=False, uri_tx=None, uri_rx=None,
                     gain_tx=None, descartar_s=0.5):
    """Un punto de medicion con los Plutos (o con una captura si archivo_entrada)."""
    from gnuradio import gr, blocks
    ov = {"bps": bps}
    if gain_tx is not None:
        ov["gain_tx"] = repr(float(gain_tx))
    pb = {}
    if archivo_entrada is None:
        pb[("iio_pluto_sink_0", "attenuation1")] = repr(float(att_tx))
        pb[("iio_pluto_source_0", "gain1")] = "'manual'"
        pb[("iio_pluto_source_0", "manual_gain1")] = repr(float(gain_rx_db))
        if uri_tx:
            pb[("iio_pluto_sink_0", "uri")] = uri_tx
        if uri_rx:
            pb[("iio_pluto_source_0", "uri")] = uri_rx
    d, mod, cls = preparar_flowgraph(GRC_SDR, ov, pb, build_dir, f"tb_sdr_bps{bps}")
    vals = gt.variables(gt.cargar_grc(GRC_SDR), ov)
    tabla = an.tabla_payloads(vals["paqueten"])
    pf = np.array(vals["payload_ref"], dtype=np.uint8) if payload_fijo else None
    if archivo_entrada is not None:
        mod.iio = _iio_falso(archivo_entrada)

    tb = cls()
    if not payload_fijo:
        reemplazar_fuente_tx(tb, blocks, tabla.ravel(), repetir=True)
    else:
        tb._tb_fuente = tb.blocks_vector_source_x_0
    sinks = agregar_puntas(tb, gr, blocks)
    if archivo_entrada is None:
        # se guarda la captura cruda para poder reprocesarla con el modo archivo
        skip = blocks.skiphead(gr.sizeof_gr_complex, int(descartar_s * vals["samp_rate"]))
        head = blocks.head(gr.sizeof_gr_complex, int(duracion * vals["samp_rate"]))
        fs = blocks.file_sink(gr.sizeof_gr_complex, captura_path, False)
        tb.connect((tb.iio_pluto_source_0, 0), (skip, 0), (head, 0), (fs, 0))
        tb.start()
        time.sleep(descartar_s + duracion + 0.5)
        tb.stop()
        tb.wait()
    else:
        correr_hasta_fin(tb, sinks["bytes"])
    tr = extraer_tramas(sinks, vals)
    res = metricas_trama(tr, vals, tabla, n_tx=None, payload_fijo=pf)
    res.update(modulacion=NOMBRE_MOD[bps], bps=bps, att_tx_db=att_tx, gain_rx_db=gain_rx_db,
               duracion_s=duracion, payload_fijo=bool(payload_fijo),
               captura=os.path.basename(captura_path or archivo_entrada or ""))
    return res, tr, vals, tabla


def potencia_archivo(path, n_max=2_000_000):
    x = np.fromfile(path, dtype=np.complex64, count=n_max)
    return float(np.mean(np.abs(x) ** 2)) if len(x) else float("nan")


# ==========================================================================
# Graficos
# ==========================================================================
def _plt():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.size": 10, "axes.grid": True, "grid.alpha": 0.3,
                         "axes.spines.top": False, "axes.spines.right": False})
    return plt


COLOR = {2: "#2563eb", 4: "#dc2626"}


def grafico_constelacion(tr, vals, trama_idx, path, titulo, lim=None):
    """Dos paneles lado a lado (antes / despues de ecualizar), misma trama,
    mismas 48 subportadoras de datos, misma escala."""
    plt = _plt()
    fftn = vals["fftn"]
    cols = [k + fftn // 2 for k in vals["dato_idx"]]   # salida de FFT con shift
    pre = tr["pre"][trama_idx][:, cols]
    post = tr["post"][trama_idx][:, cols]
    pts = np.array(vals["const_pts"])
    if lim is None:
        lim = 1.15 * max(np.abs(pre.real).max(), np.abs(pre.imag).max(),
                         np.abs(post.real).max(), np.abs(post.imag).max())
    fig, axs = plt.subplots(1, 2, figsize=(10, 4.9), constrained_layout=True)
    color_k = np.tile(np.array(vals["dato_idx"]), (pre.shape[0], 1))
    for ax, z, t in ((axs[0], pre, "Antes de ecualizar — fft_vxx_1, salida 0"),
                     (axs[1], post, "Después — digital_ofdm_frame_equalizer_vcvc_0, salida 0")):
        sc = ax.scatter(z.real.ravel(), z.imag.ravel(), c=color_k.ravel(), cmap="twilight",
                        s=12, vmin=-26, vmax=26, edgecolors="none")
        ax.scatter(pts.real, pts.imag, marker="+", c="k", s=60, lw=1.2, label="puntos ideales")
        ax.set_xlim(-lim, lim)
        ax.set_ylim(-lim, lim)
        ax.set_aspect("equal")
        ax.axhline(0, c="k", lw=0.5)
        ax.axvline(0, c="k", lw=0.5)
        ax.set_title(t, fontsize=10)
        ax.set_xlabel("En fase")
    axs[0].set_ylabel("Cuadratura")
    axs[1].legend(loc="upper right", fontsize=8)
    cb = fig.colorbar(sc, ax=axs, shrink=0.8, pad=0.02)
    cb.set_label("subportadora k")
    fig.suptitle(titulo, fontsize=10)
    fig.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return lim


def H_empirico(tr, vals, tabla):
    """H[k] estimado como promedio de Y_pre[k] / X[k] sobre todas las tramas
    (usa los simbolos transmitidos conocidos)."""
    fftn = vals["fftn"]
    cols = [k + fftn // 2 for k in vals["dato_idx"]]
    ref = simbolos_referencia(tabla, tr["nums"], vals)
    y = tr["pre"][:, :, cols]
    return np.mean(y / ref, axis=(0, 1))


# ==========================================================================
# Ejecucion de un barrido completo (simulacion)
# ==========================================================================
def barrido_sim(args, outdir):
    """Barrido en Es/N0 por subportadora. Para cada punto se usa el MISMO
    noise_amp en QPSK y 16-QAM (misma potencia de TX, mismo canal, mismo ruido):
    las dos modulaciones ven las mismas condiciones fisicas."""
    build = os.path.join(outdir, "_build")
    filas = []
    calib = {}
    # 1) calibracion de potencia con el canal sin ruido
    for bps in args.bps:
        r0, _, vals, _ = correr_sim(bps, 0.0, args.cfo, 60, build, 1)
        calib[bps] = r0["p_senal"]
        print(f"[{NOMBRE_MOD[bps]}] potencia de senal en el canal: {r0['p_senal']:.4e}", flush=True)
    ps = float(np.mean(list(calib.values())))
    nus = len(vals["dato_idx"]) + len(vals["piloto_idx"])
    amp_de = lambda esn0_db: math.sqrt(ps * vals["fftn"] / (nus * 10 ** (esn0_db / 10)))
    puntos = [(e, amp_de(e)) for e in args.esn0] + [(None, a) for a in args.noise_amp]
    for bps in args.bps:
        for i, (e, amp) in enumerate(puntos):
            res, tr, vals, tabla = correr_sim(bps, amp, args.cfo, args.tramas, build,
                                              semilla_ruido=1000 + i)
            res["esn0_objetivo_db"] = e
            res["uso"] = "barrido" if e is not None else "noise_amp_readme"
            filas.append(res)
            print(f"  {NOMBRE_MOD[bps]:6s} Es/N0={res['esn0_db']:5.1f} Eb/N0={res['ebn0_db']:5.1f} amp={amp:.4f}"
                  f"  BER={res['ber']:.2e} ({res['errores']}/{res['bits_comparados']})"
                  f"  perdidas={res['tramas_perdidas']}/{res['tramas_esperadas']}"
                  f"  EVM={res['evm_pct']:.1f}%  ctrl={res['ber_control_vecina']:.3f}  [{res['duracion_s']} s]",
                  flush=True)

    # 2) corridas para constelaciones: mismo noise_amp, misma semilla, misma trama
    amp_c = amp_de(args.esn0_constelacion)
    corr = {}
    for bps in args.bps:
        res_c, tr_c, vals_c, tabla_c = correr_sim(bps, amp_c, args.cfo, 300, build, semilla_ruido=7)
        res_c["esn0_objetivo_db"] = args.esn0_constelacion
        res_c["uso"] = "constelacion"
        corr[bps] = dict(tr=tr_c, vals=vals_c, tabla=tabla_c, res=res_c)
    comunes = set.intersection(*[set(an.desenrollar(r["tr"]["nums"]).tolist()) for r in corr.values()])
    trama = min(comunes, key=lambda n: abs(n - args.trama_constelacion))
    lim = 0
    for bps, r in corr.items():
        r["idx"] = int(np.where(an.desenrollar(r["tr"]["nums"]) == trama)[0][0])
        cols = [k + r["vals"]["fftn"] // 2 for k in r["vals"]["dato_idx"]]
        for z in (r["tr"]["pre"][r["idx"]][:, cols], r["tr"]["post"][r["idx"]][:, cols]):
            lim = max(lim, np.abs(z.real).max(), np.abs(z.imag).max())
    lim = math.ceil(lim * 1.08 * 4) / 4
    for bps, r in corr.items():
        p = os.path.join(outdir, f"constelacion_{NOMBRE_MOD[bps].replace('-', '').lower()}.png")
        grafico_constelacion(r["tr"], r["vals"], r["idx"], p,
                             f"{NOMBRE_MOD[bps]} · trama packet_num={trama} · Es/N0 = {r['res']['esn0_db']:.1f} dB · "
                             f"CFO canal = {args.cfo:.0f} Hz · 48 subportadoras de datos × {r['vals']['n_ofdm_sym']} símbolos",
                             lim=lim)
        cols = [k + r["vals"]["fftn"] // 2 for k in r["vals"]["dato_idx"]]
        ref = simbolos_referencia(r["tabla"], r["tr"]["nums"][[r["idx"]]], r["vals"])[0]
        pre = r["tr"]["pre"][r["idx"]][:, cols]
        post = r["tr"]["post"][r["idx"]][:, cols]
        r["res"].update(
            trama_constelacion=trama,
            evm_pre_eq_pct=an.evm_data_aided(pre.ravel(), ref.ravel()),
            evm_post_eq_trama_pct=an.evm_data_aided(post.ravel(), ref.ravel()),
            ser_pre_eq=float(np.mean(_decidir(pre.ravel(), r["vals"]) != _decidir(ref.ravel(), r["vals"]))),
            ser_post_eq=float(np.mean(_decidir(post.ravel(), r["vals"]) != _decidir(ref.ravel(), r["vals"]))),
            limite_ejes=lim,
        )
        r["res"].update(deriva_fase(r["tr"], r["vals"], r["tabla"]))
        filas.append(r["res"])

    _grafico_canal(corr, outdir)
    _grafico_evm_por_simbolo(corr, outdir)
    _graficos_barrido(filas, outdir, args)
    return filas, calib


def deriva_fase(tr, vals, tabla):
    """Error de fase comun (CPE) por simbolo, medido antes de ecualizar contra
    el canal promedio: muestra el CFO residual que deja el S&C."""
    ok = an.desenrollar(tr["nums"]) < len(tr["nums"]) + 10
    cols = [k + vals["fftn"] // 2 for k in vals["dato_idx"]]
    Y = tr["pre"][:, :, cols]
    X = simbolos_referencia(tabla, tr["nums"], vals)
    H = np.mean(Y / X, axis=(0, 1))
    cpe = np.unwrap(np.angle(np.sum(Y * np.conj(H * X), axis=2)), axis=1)
    pend = np.array([np.polyfit(np.arange(cpe.shape[1]), c, 1)[0] for c in cpe])
    tsym = (vals["fftn"] + vals["prefixsamples"]) / vals["samp_rate"]
    return dict(cfo_residual_rms_hz=float(np.std(pend) / (2 * np.pi * tsym)),
                cpe_fin_trama_rms_grados=float(np.degrees(np.std(cpe[:, -1] - cpe[:, 0]))))


def _grafico_evm_por_simbolo(corr, outdir):
    plt = _plt()
    fig, ax = plt.subplots(figsize=(6.5, 3.6), constrained_layout=True)
    for bps, r in corr.items():
        ok = np.ones(len(r["tr"]["nums"]), bool)
        R = simbolos_referencia(r["tabla"], r["tr"]["nums"], r["vals"])
        S = r["tr"]["simbolos"]
        e = 100 * np.sqrt((np.abs(S - R) ** 2).mean((0, 2)) / np.mean(np.abs(R) ** 2))
        ax.plot(np.arange(1, len(e) + 1), e, "o-", c=COLOR[bps], label=NOMBRE_MOD[bps])
    ax.set_xlabel("símbolo de payload dentro de la trama")
    ax.set_ylabel("EVM RMS (%)")
    ax.set_title("EVM a la salida del ecualizador según la posición en la trama", fontsize=10)
    ax.legend()
    fig.savefig(os.path.join(outdir, "evm_por_simbolo.png"), dpi=150)
    plt.close(fig)


def _decidir(z, vals):
    pts = np.array(vals["const_pts"])
    return np.abs(z[:, None] - pts[None, :]).argmin(1)


def _grafico_canal(resumen, outdir):
    """Canal visto antes de ecualizar. Se estima por trama (Y/X promediado en los
    8 simbolos) porque la posicion de la ventana FFT cambia de trama a trama y
    eso agrega una rampa de fase distinta en cada una."""
    plt = _plt()
    r = next(iter(dict(resumen).values()))
    vals, tr = r["vals"], r["tr"]
    fftn = vals["fftn"]
    k = np.array(vals["dato_idx"])
    cols = [kk + fftn // 2 for kk in k]
    X = simbolos_referencia(r["tabla"], tr["nums"], vals)
    Hf = np.mean(tr["pre"][:, :, cols] / X, axis=1)            # (tramas, 48)
    ajuste = np.array([np.polyfit(k, np.unwrap(np.angle(h)), 1) for h in Hf])
    pend, fase0 = ajuste[:, 0], ajuste[:, 1]
    despl = -pend * fftn / (2 * np.pi)                          # muestras que la ventana arranca antes
    # se quita la rampa Y la fase comun de cada trama (la fase que acumula el
    # Frequency Mod de la correccion de CFO es distinta en cada trama)
    Hc = Hf * np.exp(-1j * (np.outer(pend, k) + fase0[:, None]))
    Hm = np.mean(Hc, axis=0)
    taps = np.array([1, 0.2, 0.3j, 0.1])
    Ht = np.array([np.sum(taps * np.exp(-2j * np.pi * kk * np.arange(4) / fftn)) for kk in k])
    g_teo = fftn * vals["gain_tx"] * vals["gain_rx"] / math.sqrt(len(k) + len(vals["piloto_idx"]))
    fig, axs = plt.subplots(1, 3, figsize=(13, 3.6), constrained_layout=True)
    axs[0].plot(k, 20 * np.log10(np.abs(Hm)), "o", ms=4, label="medido en fft_vxx_1")
    axs[0].plot(k, 20 * np.log10(g_teo * np.abs(Ht)), "-", c="k", lw=1,
                label="64·gain_tx·gain_rx/√52 · FFT{[1, 0.2, 0.3j, 0.1]}")
    axs[0].set_xlabel("subportadora k")
    axs[0].set_ylabel("|H[k]| (dB)")
    axs[0].legend(fontsize=7.5)
    axs[0].set_title("Módulo: lo pone el multicamino", fontsize=10)
    ph_m = np.unwrap(np.angle(Hm))
    ph_t0 = np.unwrap(np.angle(Ht))
    # el ajuste lineal por trama tambien se lleva la parte lineal de la fase del
    # multicamino: para comparar, se le quita lo mismo a la curva teorica
    lin_t = np.polyfit(k, ph_t0, 1)
    ph_t = ph_t0 - np.polyval(lin_t, k)
    off = np.mean(ph_m - ph_t)
    axs[1].plot(k, np.degrees(ph_m - off), "o", ms=4, label="medido, sin la rampa de cada trama")
    axs[1].plot(k, np.degrees(ph_t), "-", c="k", lw=1, label="multicamino (sin su parte lineal)")
    axs[1].set_xlabel("subportadora k")
    axs[1].set_ylabel("fase (°)")
    axs[1].legend(fontsize=7.5)
    axs[1].set_title("Fase sin la rampa ni la fase común de cada trama", fontsize=10)
    vals_d, cnt = np.unique(np.round(despl).astype(int), return_counts=True)
    axs[2].bar(vals_d, 100 * cnt / cnt.sum(), color="#64748b")
    axs[2].set_xlabel("inicio de la ventana FFT antes del símbolo (muestras)")
    axs[2].set_ylabel("% de tramas")
    axs[2].set_title(f"Rampa de fase: {np.degrees(np.mean(pend)):.0f}°/subportadora en promedio", fontsize=10)
    fig.savefig(os.path.join(outdir, "canal_H_antes_de_ecualizar.png"), dpi=150, bbox_inches="tight")
    plt.close(fig)
    with open(os.path.join(outdir, "canal_H.json"), "w") as f:
        json.dump(dict(
            ventana_fft_adelantada_muestras_media=float(np.mean(despl)),
            retardo_grupo_multicamino_muestras=float(-lin_t[0] * fftn / (2 * np.pi)),
            ventana_fft_adelantada_sin_multicamino_muestras=float(np.mean(despl) + lin_t[0] * fftn / (2 * np.pi)),
            ventana_fft_adelantada_muestras_std=float(np.std(despl)),
            ventana_fft_adelantada_histograma={int(v): int(c) for v, c in zip(vals_d, cnt)},
            pendiente_fase_media_grados_por_subportadora=float(np.degrees(np.mean(pend))),
            fase_comun_por_trama_dispersion_grados=float(np.degrees(np.std(np.angle(np.exp(1j * fase0))))),
            correlacion_modulo_medido_vs_multicamino=float(np.corrcoef(np.abs(Hm), np.abs(Ht))[0, 1]),
            ganancia_media_medida=float(np.mean(np.abs(Hm))),
            ganancia_media_teorica=float(g_teo * np.mean(np.abs(Ht))),
            tramas=int(len(Hf))), f, indent=2)


def _graficos_barrido(filas, outdir, args):
    plt = _plt()
    barr = [f for f in filas if f.get("uso") == "barrido"]
    if not barr:
        return
    Hk = _H_teorico()
    fig, axs = plt.subplots(1, 2, figsize=(12, 4.8), constrained_layout=True)
    for j, (eje, etiqueta) in enumerate((("esn0_db", "Es/N0 por subportadora (dB)  —  mismo ruido para ambas"),
                                         ("ebn0_db", "Eb/N0 (dB)"))):
        ax = axs[j]
        x_t = np.linspace(-2, 30, 300)
        for bps in sorted({f["bps"] for f in barr}):
            fs = sorted([f for f in barr if f["bps"] == bps], key=lambda f: f["esn0_db"])
            c = COLOR[bps]
            desp = 10 * math.log10(bps) if eje == "esn0_db" else 0.0   # Es/N0 = Eb/N0 + 10log(bps)
            ebt = 10 ** ((x_t - desp) / 10)
            ax.semilogy(x_t, an.ber_teorica(ebt, bps), ":", c=c, lw=1.2,
                        label=f"{NOMBRE_MOD[bps]} teórica AWGN")
            ax.semilogy(x_t, an.ber_teorica_canal(ebt, bps, Hk), "--", c=c, lw=1, alpha=0.7,
                        label=f"{NOMBRE_MOD[bps]} teórica con |H[k]|, canal conocido")
            con = [f for f in fs if f["errores"] > 0]
            ax.semilogy([f[eje] for f in con], [f["ber"] for f in con], "o-", c=c, ms=6, lw=1.8,
                        label=f"{NOMBRE_MOD[bps]} testbench")
            for f in [f for f in fs if f["errores"] == 0 and f["bits_comparados"] > 0]:
                ax.semilogy(f[eje], 1 / f["bits_comparados"], "v", c=c, ms=7, mfc="white")
        ax.set_ylim(1e-6, 0.5)
        ax.set_xlim(0, 30)
        ax.set_xlabel(etiqueta)
        ax.set_ylabel("BER")
    axs[0].legend(fontsize=7.5, loc="lower left")
    axs[1].text(0.98, 0.98, "▽ = 0 errores: cota 1/bits comparados", transform=axs[1].transAxes,
                ha="right", va="top", fontsize=8)
    fig.suptitle(f"BER · canal multicamino [1, 0.2, 0.3j, 0.1] + AWGN · CFO {args.cfo:.0f} Hz · "
                 f"{args.tramas} tramas por punto · parámetros de TransceptorSimulado_S&C.grc", fontsize=10)
    fig.savefig(os.path.join(outdir, "ber.png"), dpi=150)
    plt.close(fig)

    fig, axs = plt.subplots(1, 2, figsize=(11, 3.8), constrained_layout=True)
    for bps in sorted({f["bps"] for f in barr}):
        fs = sorted([f for f in barr if f["bps"] == bps], key=lambda f: f["esn0_db"])
        x = [f["esn0_db"] for f in fs]
        axs[0].plot(x, [100 * f["fraccion_perdidas"] for f in fs], "o-", c=COLOR[bps], label=NOMBRE_MOD[bps])
        axs[1].plot(x, [f["evm_pct"] for f in fs], "o-", c=COLOR[bps], label=NOMBRE_MOD[bps])
    axs[0].set_ylabel("tramas perdidas (%)")
    axs[0].set_yscale("symlog", linthresh=1)
    axs[1].set_ylabel("EVM RMS (%)")
    for a in axs:
        a.set_xlabel("Es/N0 por subportadora (dB)")
        a.legend(fontsize=8)
    fig.savefig(os.path.join(outdir, "perdidas_y_evm.png"), dpi=150)
    plt.close(fig)


def _H_teorico():
    taps = np.array([1, 0.2, 0.3j, 0.1])
    vals = gt.variables(gt.cargar_grc(GRC_SIM))
    return np.array([np.sum(taps * np.exp(-2j * np.pi * k * np.arange(4) / vals["fftn"]))
                     for k in vals["dato_idx"]])


# ==========================================================================
# Experimentos de diagnostico (no cambian el .grc: solo se aplican en la corrida)
# ==========================================================================
EQ_DFE = ("digital.ofdm_equalizer_simpledfe(fftn, constelacion.base(), (dato_idx,), (piloto_idx,), "
          "(piloto_valores,), 1, {a}, True, True)")
EQ_STATIC = "digital.ofdm_equalizer_static(fftn, (dato_idx,), (piloto_idx,), (piloto_valores,), 1, True)"


def _hook_separacion(G):
    """Inserta G ceros despues de cada trama (digital.burst_shaper_cc) entre el
    prefijador ciclico y la ganancia de TX."""
    from gnuradio import digital

    def h(tb):
        tb.disconnect((tb.digital_ofdm_cyclic_prefixer_0, 0), (tb.blocks_multiply_const_vxx_0, 0))
        tb._bs = digital.burst_shaper_cc([], 0, int(G), False, "packet_len")
        tb.connect((tb.digital_ofdm_cyclic_prefixer_0, 0), (tb._bs, 0), (tb.blocks_multiply_const_vxx_0, 0))
    return h


def diagnostico(args, outdir):
    build = os.path.join(outdir, "_build")
    filas = []
    r0, _, vals, _ = correr_sim(2, 0.0, args.cfo, 60, build, 1)
    nus = len(vals["dato_idx"]) + len(vals["piloto_idx"])
    amp = math.sqrt(r0["p_senal"] * vals["fftn"] / (nus * 10 ** (args.esn0 / 10)))
    for bps in (2, 4):
        for G in (0, 20):
            for a in (0.0, amp):
                res, *_ = correr_sim(bps, a, args.cfo, args.tramas, build, 11,
                                     hook=_hook_separacion(G) if G else None)
                res.update(experimento="separacion_entre_tramas",
                           variante=f"{G} muestras de silencio" + (" (proyecto)" if G == 0 else ""))
                filas.append(res)
                print(f"[sep] {NOMBRE_MOD[bps]} G={G} amp={a:.4f}: perdidas {res['tramas_perdidas']}/"
                      f"{res['tramas_esperadas']}  BER={res['ber']:.2e}", flush=True)
        for nombre, eq in (("simpledfe alpha=0.1 (proyecto)", EQ_DFE.format(a=0.1)),
                           ("simpledfe alpha=0.3", EQ_DFE.format(a=0.3)),
                           ("static (sin seguimiento)", EQ_STATIC)):
            res, tr, vals, tabla = correr_sim(
                bps, amp, args.cfo, args.tramas, build, 12,
                params_bloques={("digital_ofdm_frame_equalizer_vcvc_0", "equalizer"): eq})
            R = simbolos_referencia(tabla, tr["nums"], vals)
            e = 100 * np.sqrt((np.abs(tr["simbolos"] - R) ** 2).mean((0, 2)) / np.mean(np.abs(R) ** 2))
            res.update(experimento="ecualizador_payload", variante=nombre,
                       evm_primer_simbolo_pct=float(e[0]), evm_ultimo_simbolo_pct=float(e[-1]))
            res.update(deriva_fase(tr, vals, tabla))
            filas.append(res)
            print(f"[eq]  {NOMBRE_MOD[bps]} {nombre:32s} BER={res['ber']:.2e} EVM={res['evm_pct']:.1f}% "
                  f"(1er simb {e[0]:.1f}%, ultimo {e[-1]:.1f}%)", flush=True)
    return filas


# ==========================================================================
# Salida
# ==========================================================================
COLUMNAS = ["modulacion", "bps", "uso", "esn0_objetivo_db", "ebn0_db", "esn0_db", "snr_tiempo_db",
            "noise_amp", "cfo_hz", "att_tx_db", "gain_rx_db", "n_tramas_tx", "tramas_esperadas",
            "tramas_rx", "tramas_perdidas", "fraccion_perdidas", "tramas_espurias",
            "tramas_duplicadas", "bits_comparados", "errores", "ber", "tramas_con_error",
            "ber_control_vecina", "evm_pct", "evm_decision_pct", "snr_evm_db", "evm_pre_eq_pct",
            "evm_post_eq_trama_pct", "ser_pre_eq", "ser_post_eq", "triggers_sc", "headers_parseados",
            "headers_crc_fallido", "headers_validos", "p_senal", "semilla_ruido", "captura",
            "payload_fijo", "duracion_s", "trama_constelacion", "limite_ejes",
            "cfo_residual_rms_hz", "cpe_fin_trama_rms_grados", "experimento", "variante",
            "evm_primer_simbolo_pct", "evm_ultimo_simbolo_pct"]


def guardar(filas, outdir, params):
    import csv
    with open(os.path.join(outdir, "resultados.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNAS, extrasaction="ignore")
        w.writeheader()
        for r in filas:
            w.writerow({k: r.get(k, "") for k in COLUMNAS})
    with open(os.path.join(outdir, "parametros.json"), "w") as f:
        json.dump(params, f, indent=2, ensure_ascii=False, default=str)


def parametros_proyecto(grc, overrides=None):
    v = gt.variables(gt.cargar_grc(grc), overrides)
    claves = ["fftn", "subcarryn", "subcarrypilon", "prefixsamples", "samp_rate", "frf", "n_ofdm_sym",
              "paqueten", "dato_idx", "piloto_idx", "piloto_valores", "gain_tx", "gain_rx",
              "retardo_inicio", "noise_amp", "cfo", "bps"]
    return {k: v[k] for k in claves if k in v}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="modo", required=True)

    s = sub.add_parser("sim", help="barrido BER/EVM con el canal simulado del .grc")
    s.add_argument("--bps", type=int, nargs="+", default=[2, 4], help="2=QPSK, 4=16-QAM")
    s.add_argument("--esn0", type=float, nargs="+",
                   default=[8, 10, 12, 14, 16, 18, 20, 22, 24, 26, 28],
                   help="puntos de Es/N0 por subportadora (dB); mismo noise_amp para ambas modulaciones")
    s.add_argument("--noise-amp", type=float, nargs="*", default=[0.025, 0.04, 0.06],
                   help="puntos extra con noise_amp fijo (los del README)")
    s.add_argument("--cfo", type=float, default=0.0, help="CFO del canal (Hz); 0 = valor del .grc")
    s.add_argument("--tramas", type=int, default=2000, help="tramas por punto (< 4096)")
    s.add_argument("--esn0-constelacion", type=float, default=24.0)
    s.add_argument("--trama-constelacion", type=int, default=100)
    s.add_argument("--salida", default=None)

    s = sub.add_parser("diag", help="experimentos de diagnostico: separacion entre tramas y ecualizador")
    s.add_argument("--esn0", type=float, default=22.0)
    s.add_argument("--cfo", type=float, default=0.0)
    s.add_argument("--tramas", type=int, default=1000)
    s.add_argument("--salida", default=None)

    s = sub.add_parser("sdr", help="mediciones con dos ADALM-Pluto (Transceptor_SDR.grc)")
    s.add_argument("--bps", type=int, nargs="+", default=[2, 4])
    s.add_argument("--att", type=float, nargs="+", default=[10, 20, 30, 40, 50, 60],
                   help="atenuacion del Pluto TX (dB), un punto por valor")
    s.add_argument("--gain-rx", type=float, default=40, help="ganancia manual del Pluto RX (dB)")
    s.add_argument("--duracion", type=float, default=3.0, help="segundos capturados por punto")
    s.add_argument("--uri-tx", default=None)
    s.add_argument("--uri-rx", default=None)
    s.add_argument("--salida", default=None)
    s.add_argument("--simular-con", default=None, help=argparse.SUPPRESS)  # prueba sin hardware

    s = sub.add_parser("archivo", help="procesar una captura .c64 con el RX de Transceptor_SDR.grc")
    s.add_argument("--captura", required=True)
    s.add_argument("--bps", type=int, default=2)
    s.add_argument("--payload-fijo", action="store_true",
                   help="la captura se hizo con el TX del .grc (siempre payload_ref)")
    s.add_argument("--salida", default=None)

    args = ap.parse_args()
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    outdir = args.salida or os.path.join(REPO, "resultados", f"{stamp}_{args.modo}")
    os.makedirs(outdir, exist_ok=True)
    from gnuradio import gr
    params = dict(modo=args.modo, fecha=stamp, git=git_rev(), gnuradio=gr.version(),
                  argumentos=vars(args), puntas={k: f"{b}:{p}" for k, (b, p) in PUNTAS.items()})

    if args.modo == "sim":
        params["grc"] = os.path.basename(GRC_SIM)
        params["parametros_grc"] = parametros_proyecto(GRC_SIM)
        params["definiciones"] = {
            "ebn0": "Es/N0 por subportadora / bps; Es/N0 = Ps*fftn/(n_uso*noise_amp^2), "
                    "Ps medida a la salida de canal_cfo (antes del ruido). No incluye la perdida del CP.",
            "ber": "errores/bits_comparados, solo tramas recibidas, alineadas por packet_num del header",
            "tramas_perdidas": "tramas transmitidas (packet_num 0..N-1) que no salieron del RX",
            "ber_control_vecina": "BER de cada trama contra el payload de la trama siguiente (~0.5 si la alineacion es correcta)",
            "evm_pct": "EVM RMS de la salida del serializador contra los simbolos transmitidos",
        }
        filas, calib = barrido_sim(args, outdir)
        params["potencia_senal_calibrada"] = {NOMBRE_MOD[k]: v for k, v in calib.items()}
    elif args.modo == "diag":
        params["grc"] = os.path.basename(GRC_SIM)
        params["parametros_grc"] = parametros_proyecto(GRC_SIM)
        filas = diagnostico(args, outdir)
    else:
        params["grc"] = os.path.basename(GRC_SDR)
        params["parametros_grc"] = parametros_proyecto(GRC_SDR)
        filas = []
        build = os.path.join(outdir, "_build")
        if args.modo == "archivo":
            for_bps = args.bps
            res, tr, vals, tabla = correr_sdr_punto(for_bps, None, None, None, build, None,
                                                    archivo_entrada=args.captura,
                                                    payload_fijo=args.payload_fijo)
            res["p_senal"] = potencia_archivo(args.captura)
            filas.append(res)
            print(json.dumps(res, indent=1, default=str))
            if len(tr["nums"]):
                grafico_constelacion(tr, vals, len(tr["nums"]) // 2,
                                     os.path.join(outdir, f"constelacion_{NOMBRE_MOD[for_bps]}.png"),
                                     f"{NOMBRE_MOD[for_bps]} · captura {os.path.basename(args.captura)}")
        else:
            capdir = os.path.join(outdir, "capturas")
            os.makedirs(capdir, exist_ok=True)
            for bps in args.bps:
                for att in args.att:
                    cap = os.path.join(capdir, f"{NOMBRE_MOD[bps]}_att{att:g}.c64")
                    if args.simular_con:
                        res, tr, vals, tabla = correr_sdr_punto(bps, att, args.gain_rx, args.duracion, build,
                                                                cap, archivo_entrada=args.simular_con)
                    else:
                        correr_sdr_punto(bps, att, args.gain_rx, args.duracion, build, cap,
                                         uri_tx=args.uri_tx, uri_rx=args.uri_rx)
                        # reprocesar la captura guardada (mismo RX, sin perder muestras)
                        res, tr, vals, tabla = correr_sdr_punto(bps, att, args.gain_rx, args.duracion,
                                                                build, None, archivo_entrada=cap)
                        res["captura"] = os.path.basename(cap)
                    res["p_senal"] = potencia_archivo(cap) if os.path.exists(cap) else float("nan")
                    filas.append(res)
                    print(f"[{NOMBRE_MOD[bps]} att={att:g} dB] BER={res['ber']:.2e} "
                          f"({res['errores']}/{res['bits_comparados']}) perdidas={res['tramas_perdidas']}"
                          f"/{res['tramas_esperadas']} EVM={res['evm_pct']:.1f}% SNR_EVM={res['snr_evm_db']:.1f} dB",
                          flush=True)
                    if len(tr["nums"]):
                        grafico_constelacion(tr, vals, len(tr["nums"]) // 2,
                                             os.path.join(outdir, f"constelacion_{NOMBRE_MOD[bps]}_att{att:g}.png"),
                                             f"{NOMBRE_MOD[bps]} · Pluto · att TX {att:g} dB")
            _grafico_sdr(filas, outdir)
    guardar(filas, outdir, params)
    print("Resultados en", outdir)


def _grafico_sdr(filas, outdir):
    plt = _plt()
    fig, ax = plt.subplots(figsize=(7.5, 5), constrained_layout=True)
    eb = np.linspace(0, 25, 200)
    for bps in sorted({f["bps"] for f in filas}):
        fs = sorted([f for f in filas if f["bps"] == bps and f["bits_comparados"] > 0],
                    key=lambda f: f["snr_evm_db"])
        if not fs:
            continue
        x = np.array([f["snr_evm_db"] - 10 * math.log10(bps) for f in fs])
        y = np.array([max(f["ber"], 0.5 / f["bits_comparados"]) for f in fs])
        ax.semilogy(eb, an.ber_teorica(10 ** (eb / 10), bps), ":", c=COLOR[bps], label=f"{NOMBRE_MOD[bps]} teórica AWGN")
        ax.semilogy(x, y, "o-", c=COLOR[bps], label=f"{NOMBRE_MOD[bps]} Pluto (Eb/N0 estimada por EVM)")
    ax.set_xlabel("Eb/N0 estimada = SNR_EVM − 10·log10(bps) (dB)")
    ax.set_ylabel("BER")
    ax.set_ylim(1e-6, 0.5)
    ax.legend(fontsize=8)
    fig.savefig(os.path.join(outdir, "ber_sdr.png"), dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    main()
