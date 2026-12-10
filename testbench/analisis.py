"""
Analisis offline de lo que capturan las puntas del testbench:
alineacion de tramas por packet_num, BER, tramas perdidas, EVM, curvas teoricas.
"""
import math

import numpy as np

HEADER_NUM_BITS = 12          # packet_header_default: 12 bits de numero de paquete
HEADER_NUM_MOD = 1 << HEADER_NUM_BITS


# --------------------------------------------------------------------------
# Tabla de payloads: cada trama lleva un payload distinto, elegido por su
# numero de paquete. P divide a 4096 para que la vuelta del contador de 12 bits
# del header no rompa la correspondencia.
# --------------------------------------------------------------------------
def tabla_payloads(paqueten, n_payloads=256, semilla=2026):
    assert HEADER_NUM_MOD % n_payloads == 0
    rng = np.random.default_rng(semilla)
    return rng.integers(0, 256, size=(n_payloads, paqueten), dtype=np.uint8)


def bytes_a_simbolos(bytes_, bps):
    """Igual que blocks.repack_bits_bb(8, bps, LSB_FIRST): indice de simbolo."""
    bits = np.unpackbits(np.asarray(bytes_, dtype=np.uint8)[..., None], axis=-1,
                         bitorder="little").reshape(*np.shape(bytes_)[:-1], -1)
    bits = bits.reshape(*bits.shape[:-1], -1, bps)
    pesos = 1 << np.arange(bps)
    return (bits * pesos).sum(-1)


def desenrollar(nums, mod=HEADER_NUM_MOD):
    """Desenrolla una secuencia de numeros de paquete de 12 bits."""
    out, base, prev = [], 0, None
    for n in nums:
        if prev is not None and n < prev - mod // 2:
            base += mod
        out.append(n + base)
        prev = n
    return np.array(out, dtype=np.int64)


def tags_por_clave(tags, clave):
    import pmt
    res = [(t.offset, pmt.to_python(t.value)) for t in tags if pmt.symbol_to_string(t.key) == clave]
    res.sort()
    return res


def calcular_ber(rx_bytes, nums_rx, tabla, n_tx=None, payload_fijo=None):
    """Compara cada trama recibida con el payload que la genero.

    rx_bytes : array (n_tramas_rx, paqueten) en orden de llegada
    nums_rx  : numero de paquete (12 bits) de cada trama recibida
    n_tx     : cantidad de tramas transmitidas que cuentan (simulacion). None en SDR.
    Devuelve dict con bits comparados, errores, BER, tramas perdidas, espurias y
    un control de alineacion (BER contra la trama vecina, deberia dar ~0.5).
    """
    P = tabla.shape[0]
    nums_rx = np.asarray(nums_rx, dtype=np.int64)
    out = {}
    if len(nums_rx) == 0:
        out.update(tramas_rx=0, bits_comparados=0, errores=0, ber=float("nan"),
                   tramas_esperadas=int(n_tx) if n_tx else 0,
                   tramas_perdidas=int(n_tx) if n_tx else 0,
                   fraccion_perdidas=1.0 if n_tx else float("nan"),
                   tramas_espurias=0, tramas_duplicadas=0, ber_control_vecina=float("nan"),
                   tramas_con_error=0)
        return out

    if n_tx is not None:
        # simulacion: el TX numera desde 0, sin vuelta si n_tx < 4096
        absn = desenrollar(nums_rx)
        validas = (absn >= 0) & (absn < n_tx)
        esperadas = int(n_tx)
    else:
        absn = desenrollar(nums_rx)
        validas = np.ones(len(absn), bool)
        esperadas = int(absn.max() - absn.min() + 1)

    # duplicados (la misma trama entregada dos veces)
    _, idx_unicos = np.unique(absn, return_index=True)
    dup = np.ones(len(absn), bool)
    dup[idx_unicos] = False
    usar = validas & ~dup

    ref = payload_fijo[None, :] if payload_fijo is not None else tabla[absn % P]
    errores_trama = np.unpackbits(rx_bytes ^ ref, axis=1).sum(1)
    bits_trama = rx_bytes.shape[1] * 8

    # control de alineacion: misma trama recibida contra el payload de la trama
    # siguiente. Si la alineacion es correcta debe dar BER ~0.5.
    if payload_fijo is None:
        ref_vec = tabla[(absn + 1) % P]
        ctrl = np.unpackbits(rx_bytes[usar] ^ ref_vec[usar], axis=1).sum() / max(1, usar.sum() * bits_trama)
    else:
        ctrl = float("nan")

    n_ok = int(usar.sum())
    errores = int(errores_trama[usar].sum())
    bits = n_ok * bits_trama
    perdidas = esperadas - len(np.unique(absn[validas]))
    out.update(
        tramas_rx=int(len(absn)),
        tramas_esperadas=esperadas,
        tramas_perdidas=int(perdidas),
        fraccion_perdidas=perdidas / esperadas if esperadas else float("nan"),
        tramas_espurias=int((~validas).sum()),
        tramas_duplicadas=int(dup.sum()),
        bits_comparados=int(bits),
        errores=errores,
        ber=errores / bits if bits else float("nan"),
        tramas_con_error=int((errores_trama[usar] > 0).sum()),
        ber_control_vecina=float(ctrl),
    )
    return out


def evm_data_aided(simbolos_rx, simbolos_ref):
    """EVM RMS (%) contra los simbolos realmente transmitidos (no contra la decision)."""
    e = simbolos_rx - simbolos_ref
    return 100 * math.sqrt(np.mean(np.abs(e) ** 2) / np.mean(np.abs(simbolos_ref) ** 2))


def evm_decision(simbolos_rx, puntos):
    """EVM RMS (%) contra el punto de constelacion mas cercano (lo que mide meas_evm_cc)."""
    d = np.abs(simbolos_rx[:, None] - puntos[None, :])
    dec = puntos[d.argmin(1)]
    return 100 * math.sqrt(np.mean(np.abs(simbolos_rx - dec) ** 2) / np.mean(np.abs(puntos) ** 2))


# --------------------------------------------------------------------------
# Teoria (AWGN, mapeo Gray)
# --------------------------------------------------------------------------
def Q(x):
    return 0.5 * np.vectorize(math.erfc)(np.asarray(x) / math.sqrt(2))


def ber_teorica(ebn0_lin, bps):
    g = np.asarray(ebn0_lin, dtype=float)
    if bps == 2:
        return Q(np.sqrt(2 * g))
    if bps == 4:
        a = np.sqrt(4 * g / 5)
        return 0.75 * Q(a) + 0.5 * Q(3 * a) - 0.25 * Q(5 * a)
    raise ValueError(bps)


def ber_teorica_canal(ebn0_lin, bps, H):
    """Promedio de la BER AWGN sobre las subportadoras, cada una con su |H[k]|^2.
    Supone canal conocido perfectamente (cota optimista para nuestro receptor)."""
    g = np.abs(H) ** 2 / np.mean(np.abs(H) ** 2)
    ebn0_lin = np.atleast_1d(ebn0_lin)
    return np.array([np.mean(ber_teorica(e * g, bps)) for e in ebn0_lin])
