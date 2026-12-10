# Inventario de mediciones (al 10/12/2026)

Referencias: consigna de la cátedra (Etapas 1–4 y pedido de "curva BER vs SNR,
preferentemente experimental, con referencia de simulación"), los `.grc` del
repo, el `README.md` y las corridas del testbench (`testbench/`).

Estado: **✅** disponible · **🆕** nuevo, generado por el testbench · **⚠️** parcial
(se ve en la GUI o está en el texto, pero no quedó guardado) · **❌** falta.

## Simulación

| # | Medición | QPSK | 16-QAM |
|---|---|---|---|
| 1 | Constelación del modulador y del allocator (Etapa 1) | ⚠️ en vivo en `Transmisor.grc`, sin captura | ⚠️ ídem con `bps = 4`, sin captura |
| 2 | Señal OFDM en el tiempo (Etapa 1) | ⚠️ `Transmisor.grc`, sin captura | ⚠️ ídem |
| 3 | Espectro TX / RX | ✅ `Screenshots/261209142500_TransceptorSimulado_SC.png` | ❌ falta captura (el espectro no depende de la modulación) |
| 4 | Bits recuperados sin ruido (error nulo) | ✅ README §Etapa 2 (`Receptor.grc`) · 🆕 `resultados/diag` (0 errores en 1000 tramas) | ✅ README §Etapa 2 · 🆕 `resultados/diag` |
| 5 | Ruido sin S&C (`TransceptorSimulado.grc`) | ⚠️ el README dice que se midió, sin números | ❌ (quedó superado por la versión con S&C) |
| 6 | BER / EVM / tramas con `noise_amp` 0,025 · 0,04 · 0,06 | ✅ tabla del README (GUI) · 🆕 `resultados/sim/resultados.csv` (`uso = noise_amp_readme`) | 🆕 `resultados/sim/resultados.csv` |
| 7 | Curva BER vs Es/N0 y Eb/N0 con teoría | 🆕 `resultados/sim/ber.png` + csv | 🆕 `resultados/sim/ber.png` + csv |
| 8 | Bits comparados, errores, tramas perdidas por punto | 🆕 `resultados/sim/resultados.csv`, `perdidas_y_evm.png` | 🆕 ídem |
| 9 | EVM vs SNR (contra símbolo transmitido) | 🆕 `resultados/sim/perdidas_y_evm.png` | 🆕 ídem |
| 10 | Constelación antes / después de ecualizar | 🆕 `resultados/sim/constelacion_qpsk.png` | 🆕 `resultados/sim/constelacion_16qam.png` |
| 11 | Canal H[k] y posición de la ventana FFT | 🆕 `resultados/sim/canal_H_antes_de_ecualizar.png`, `canal_H.json` (no depende de la modulación) | 🆕 ídem |
| 12 | EVM según posición en la trama / CFO residual | 🆕 `resultados/sim/evm_por_simbolo.png` | 🆕 ídem |
| 13 | Barrido de CFO | ⚠️ README: 0 a ±45 kHz con `noise_amp = 0,025`, todas las tramas | ❌ (se corre con `sim --cfo`) |
| 14 | Diagnóstico: separación entre tramas y variantes de ecualizador | 🆕 `resultados/diag/resultados.csv` | 🆕 ídem |

## Pruebas con SDR (ADALM-Pluto)

| # | Medición | QPSK | 16-QAM |
|---|---|---|---|
| 15 | Primera prueba, retardo fijo, sin S&C | ⚠️ `Screenshots/261202162348_*.png`, `261202162847_*.png`: log10(BER) = −0,30 (BER ≈ 0,5), sin enlace confiable | ❌ |
| 16 | Enlace cableado con S&C: espectros TX/RX, constelación, BER | ❌ | ❌ |
| 17 | BER vs atenuación de TX (curva experimental) | ❌ → `testbench_ofdm.py sdr` | ❌ → ídem |
| 18 | Enlace inalámbrico a corta distancia | ❌ → `testbench_ofdm.py sdr` sin atenuador | ❌ → ídem |
| 19 | Variación de distancia (Etapa 4) | ❌ opcional | ❌ opcional |

## Diferencias con la tabla del README

| `noise_amp` | README (QPSK, GUI) | Testbench (QPSK, CFO 0, 2000 tramas) |
|---|---|---|
| 0,025 | todas las tramas, BER ≈ 0, EVM 11–13 % | BER = 0 (0 / 1 463 040 bits), **95 tramas perdidas (4,8 %)**, EVM 13,6 % |
| 0,04 | todas, BER 3,6·10⁻⁴, EVM 18 % | BER 3,65·10⁻⁴, 77 perdidas (3,9 %), EVM 22,2 % |
| 0,06 | ~1 % de las tramas, BER 1,4·10⁻² | BER 1,32·10⁻², 532 perdidas (26,6 %), EVM 40,2 % |

Las BER coinciden. La fracción de tramas recibidas no: en la GUI no había
forma de contarlas, y en el README se hicieron con CFO de 5–8 kHz. El testbench
mide el EVM contra el símbolo transmitido; `meas_evm_cc` lo mide contra la
decisión, que da menos cuando hay errores.
