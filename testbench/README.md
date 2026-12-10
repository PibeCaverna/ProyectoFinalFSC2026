# Testbench automático del transceptor OFDM

`testbench_ofdm.py` mide BER, tramas perdidas, EVM y constelaciones para **QPSK y
16-QAM** corriendo **los `.grc` del repo** (no una copia reescrita):

1. Lee el `.grc` (`TransceptorSimulado_S&C.grc` o `Transceptor_SDR.grc`).
2. Le quita los sinks de Qt y los bloques que sólo alimentaban a la GUI.
3. Fija las variables que se barren (`bps`, `noise_amp`, `cfo`…) y genera el
   Python con `grcc`. Todo lo demás (FFT, CP, sync words, S&C, ecualizadores,
   header, validador) sale tal cual del diagrama.
4. Engancha puntas de medición sobre bloques reales del diagrama:

| Punta | Bloque · puerto | Qué se guarda |
|---|---|---|
| `pre_eq` | `fft_vxx_1` · 0 | vectores de 64 después de la FFT de payload, antes de ecualizar |
| `post_eq` | `digital_ofdm_frame_equalizer_vcvc_0` · 0 | vectores de 64 ecualizados (`simpledfe`) |
| `simbolos` | `digital_ofdm_serializer_vcc_0` · 0 | 48 símbolos de datos por símbolo OFDM (EVM) |
| `bytes` | `blocks_repack_bits_bb_1` · 0 | bytes recuperados (BER) |
| `trigger` | `digital_ofdm_sync_sc_cfb_0` · 1 | pulsos de detección de Schmidl & Cox |
| mensajes | `digital_packet_headerparser_b_0`, `validador_header` | headers parseados / con CRC malo / válidos |

## Requisitos

GNU Radio 3.10 con sus bindings de Python, `numpy`, `matplotlib`, `pyyaml`.
En Ubuntu 24.04 los bindings son de Python 3.12: si `python3` es otro, usar
`python3.12` (o `GR_PYTHON=/usr/bin/python3.12`). Probado con GNU Radio 3.10.9.2.

## Cómo alinea la BER

El TX del `.grc` manda siempre el mismo payload (`payload_ref`), así que una
trama corrida o duplicada no se detecta. El testbench reemplaza **sólo la fuente
de bytes** del TX por una tabla de 256 payloads distintos; el `Packet Header
Generator` numera cada trama y ese `packet_num` (12 bits) viaja en el header.
En el RX el demux pone `packet_num` como etiqueta en la trama; con eso cada
trama recibida se compara contra el payload exacto que la generó.

- `bits_comparados`, `errores`, `ber`: sólo tramas recibidas.
- `tramas_perdidas`: `packet_num` transmitidos que nunca salieron del RX
  (en SDR: huecos en la secuencia de `packet_num`).
- `tramas_espurias` / `tramas_duplicadas`: headers falsos que pasaron el validador.
- `ber_control_vecina`: la misma trama comparada contra el payload de la trama
  siguiente. Tiene que dar ≈ 0,5; si diera bajo, la alineación estaría mal.
- `evm_pct`: EVM RMS contra el símbolo **transmitido** (no contra la decisión).

`--payload-fijo` (modo `archivo`) vuelve al esquema del `.grc` para procesar
capturas hechas con el TX original.

## Comandos

```bash
# Simulación: barrido de Es/N0 para QPSK y 16-QAM + constelaciones (≈ 4 min)
python3.12 testbench/testbench_ofdm.py sim

# Experimentos de diagnóstico (separación entre tramas, variantes de ecualizador)
python3.12 testbench/testbench_ofdm.py diag

# Con los dos Plutos (ver "Prueba de laboratorio")
python3.12 testbench/testbench_ofdm.py sdr --att 10 20 30 40 50 60 --gain-rx 40

# Reprocesar una captura cruda (.c64, complex64)
python3.12 testbench/testbench_ofdm.py archivo --captura cap.c64 --bps 2
```

Opciones útiles de `sim`: `--esn0 8 10 ...` (grilla), `--cfo 5000`,
`--tramas 2000`, `--noise-amp 0.025 0.04` (puntos del README), `--salida DIR`.

### Condiciones de ensayo

- Parámetros del `.grc` sin tocar: FFT 64, 48 datos + 4 pilotos, CP 16,
  8 símbolos de payload, `gain_tx = 0.25`, `gain_rx = 0.5`, multicamino
  `[1, 0.2, 0.3j, 0.1]`, retardo 437, umbral S&C 0,9, `simpledfe` α = 0,1.
- Cada punto de la grilla usa **el mismo `noise_amp` para QPSK y 16-QAM**
  (misma potencia de TX y mismo ruido) y la misma semilla de ruido.
- Es/N0 por subportadora = Ps·64 / (52·noise_amp²), con Ps medida a la salida
  de `canal_cfo` (antes del ruido). Eb/N0 = Es/N0 / bps. No incluye la pérdida
  del prefijo cíclico (−0,97 dB).
- 2000 tramas por punto (+3 de cola que se descartan: quedan atrapadas en los
  retardos del canal y del receptor).

## Salidas (`resultados/<fecha>_<modo>/`)

- `resultados.csv`: una fila por corrida (ver columnas en el código, `COLUMNAS`).
- `parametros.json`: parámetros del `.grc`, argumentos, versión de GNU Radio,
  commit del repo, puntas y definiciones.
- `ber.png`, `perdidas_y_evm.png`, `constelacion_qpsk.png`,
  `constelacion_16qam.png`, `canal_H_antes_de_ecualizar.png`,
  `evm_por_simbolo.png`, `canal_H.json`.
- `_build/`: los `.grc` modificados y el Python generado (para auditar qué se corrió).

## Prueba de laboratorio (pendiente)

1. **Conectar**: Pluto TX (`ip:192.168.39.194`) salida `TX1A` → cable SMA →
   atenuador de 30–40 dB → `RX1A` del Pluto RX (`ip:192.168.36.67`). Los dos por
   USB a la misma PC. Verificar con `iio_info -s`.
2. **Probar un punto** y mirar el EVM:
   `python3.12 testbench/testbench_ofdm.py sdr --bps 2 --att 30 --gain-rx 40 --duracion 2`
   Si `tramas_rx = 0`, bajar `--att`; si el EVM empeora al bajar la atenuación,
   el RX satura: subir `--att` o bajar `--gain-rx`.
3. **Barrido completo** (ambas modulaciones, ganancia manual en el RX):
   `python3.12 testbench/testbench_ofdm.py sdr --att 10 20 30 40 50 60 --gain-rx 40 --salida resultados/sdr_cableado`
4. **Inalámbrico** (antenas a ~1 m, sin atenuador):
   `python3.12 testbench/testbench_ofdm.py sdr --att 0 10 20 30 40 --gain-rx 50 --salida resultados/sdr_inalambrico`

Cada punto guarda la captura cruda en `capturas/` y la reprocesa con el RX de
`Transceptor_SDR.grc`. Como en el SDR no se conoce el ruido, el eje de la curva
es la SNR estimada por EVM (`snr_evm_db`). Para la presentación: `ber_sdr.png`,
las filas de `resultados.csv` (BER, bits, errores, tramas perdidas, EVM por
atenuación) y una constelación por modulación.

> El modo `sdr` está verificado de punta a punta reemplazando los Plutos por una
> captura simulada (`--simular-con`), pero **no se corrió con hardware**.
