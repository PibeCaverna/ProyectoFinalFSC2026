# Trabajo Integrador Final FSC: Transceptor OFDM
Cricco, Nicolás  
Falconieri Franco  
Matone Bruno  

## Etapa 1: Diseño del transmisor
El diseño del transmisor se puede observar en el archivo `Transmisor.grc`

### Modulador digital
El diseño del modulador se realizó de forma parámetrica, permitiendo modificar
el tipo de modulación según la cantidad de bps presente en esta, luego, los
parámetros se ajustan para obtener una constelación acorde, en torno al circulo
unitario

### Distribución OFDM
Se implementó un distribuidor OFDM con IFFT y cyclic prefixer de las mismas
carácterísticas qué el ejemplo de la documentación oficial, adaptado a los
parámetros propuestos por la cátedra.  
Notese qué la salida presenta un throttle para mantener la simulación estable,
dicho throttle debe ser removido a la hora de usar un sink SDR.  
Quedan para visualización del usuario la constelación de la modulación antes y
depués de pasar por el alocador OFDM, que agrega los simbolos piloto, Además de
el análisis temporal y frecuencial de las señales en fase y contrafase

## Etapa 2: Diseño del receptor
El diseño del receptor se puede observar en el archivo `Receptor.grc`

### Reconstrucción OFDM
Se implementó el procesamiento de datos de entrada a vectores paralelos, que
luego pasan a dominio frecuencial mediante la fft, para después reconstruir la
señal modulada contenida en las subportadoras OFDM.

### Reconstrucción del dato
Una vez recuperada la señal OFDM se recupera la señal modulada y se demodula 
con un demodulador de constelación, el error nulo con bps en 2 y 4 indica que
la señal recuperada (sin ruido) es exactamente igual a la señal generada.

## Etapa 2+1: Simulación del canal
La simulación se pede observar en el archivo `TransceptorSimulado.grc`

### Prueba con  ruido
Luego de ajustar el transceptor para que use un ecualizador que no decida el
valor recibid se midió respuesta al ruido (sin modelo de canal). Luego se 
evaluó la SNR con distintas ganancias de transmisor y distintos niveles de 
ruido

## Etapa 3: Prueba experimental
Se utilizo una copia del transceptor simulado, que se puede examinar en 
`Transceptor_SDR.grc`

### Primer Prueba, problemas de sincronización
Se realizó una primer prueba, empleando el transmisor y receptor de un mismo
SDR, solo para encontrarse con ruido puro, luego de agregar un retardo de 
muestras se logró un semblante de sincronismo, fragil pero funcional.
Dicho esto, el sincronismo era temporal y requería ajustes constantes, dejando
en evidencia la necesidad de un mecanismo de control de sincronismo  
![Primer prueba](Screenshots/261202162348_PrimerPrueba_SDR1.png)

### Sincronización Schmidl & Cox
Para reemplazar el retardo fijo se implementó la sincronización de Schmidl &
Cox (S&C), siguiendo la estructura de los ejemplos oficiales `tx_ofdm.grc` y
`rx_ofdm.grc` adaptada a nuestros parámetros. Está implementada en
`Transceptor_SDR.grc` (con los Plutos) y en `TransceptorSimulado_S&C.grc` (con
canal simulado).

#### Estructura de la trama
Cada trama tiene 11 símbolos OFDM de 80 muestras (64 + 16 de prefijo cíclico),
es decir 880 µs a 1 MS/s:

| Símbolo | Contenido | Para qué sirve |
|---|---|---|
| SYNC1 | Subportadoras pares con √2·PN | Dos mitades iguales en el tiempo: detección de trama, CFO fino y CFO entero |
| SYNC2 | Todas las subportadoras activas con PN | Estimación del canal H[k] |
| Header | 1 símbolo BPSK (`packet_header_ofdm`) | Largo del paquete, número de paquete y CRC de 8 bits |
| Payload | 8 símbolos QPSK (96 bytes) | Datos |

#### Transmisor
Los bytes se separan en dos ramas: el *Packet Header Generator* arma el header
(modulado en BPSK, más robusto) y el modulador QPSK arma el payload. Ambas se
juntan con un *Tagged Stream Mux* antes del *Carrier Allocator*, que agrega las
dos sync words al principio de cada trama.

#### Receptor
- **Detección:** el bloque *Schmidl & Cox OFDM synch* correlaciona las dos
  mitades de SYNC1. Entrega un pulso al detectar una trama y la estimación del
  CFO fino, que se corrige con un *Frequency Mod* (sensibilidad `-2/fftn`) y un
  *Multiply*.
- **Retardo de `fftn + prefixsamples`:** el bloque es causal, así que el pulso
  sale cuando ya pasó SYNC1 completo. Atrasando la señal 80 muestras, el pulso
  cae dentro del CP de SYNC1 y la ventana FFT arranca dentro del prefijo
  cíclico. En simulación el sistema funciona con retardos entre ~72 y ~84
  muestras (el CP menos lo que ocupa el multicamino).  
  ![Timing S&C](Figuras/sc_timing.png)
- **Header/Payload Demux** (`header_len = 3`): manda SYNC1, SYNC2 y el header a
  la rama de header, y espera que el parser le diga cuántos símbolos de payload
  cortar.
- **Rama de header:** FFT → *OFDM Channel Estimation* (usa las dos sync words y
  deja pasar 1 símbolo) → ecualizador → serializador → demodulador BPSK →
  *Packet Header Parser* → validador de header → demux.
- **Validador de header** (bloque Python embebido): el CRC del header es de
  8 bits, así que 1 de cada 256 headers falsos pasa como válido, con un largo
  cualquiera. Con ese largo el demux se caía (`Buffer too small for
  min_noutput_items`) y se trababa todo el flowgraph. Como todas las tramas
  miden lo mismo, el validador solo deja pasar headers con
  `frame_len = n_ofdm_sym` y responde `#f` al resto.
- **Rama de payload:** FFT → ecualizador → serializador → demodulador QPSK →
  bytes. No lleva estimador de canal: la estimación llega como etiqueta desde la
  rama de header. El ecualizador es `simpledfe` con salida suave: sigue el giro
  de fase que deja el CFO residual del S&C a lo largo de la trama y entrega
  símbolos sin decidir, por lo que el EVM sigue siendo válido.

Los mensajes `Parser returned #f` que aparecen de vez en cuando son normales:
el S&C se disparó con algo que no era una trama y el header se descartó.

### Medición de BER
Comparar el stream del TX con el del RX no sirve con el SDR: el receptor
arranca en cualquier momento y pierde tramas, así que las secuencias quedan
desalineadas y la BER da 0,5 aunque el enlace sea perfecto. Por eso:
- El TX transmite siempre el mismo payload de 96 bytes, pseudoaleatorio con
  semilla fija (`payload_ref`).
- El RX tiene su propia copia de esa secuencia (`dato_ref`). Como el receptor
  entrega paquetes completos, la comparación queda alineada aunque se pierdan
  tramas.
- **BER acumulada** (`fec_ber_bf`, en log10): todos los bits desde que arrancó
  el flowgraph.
- **BER ventana deslizante** (lineal): los últimos `bits_ventana_ber` bits
  (100 000 ≈ 0,11 s). Sirve para barrer ganancia o ruido sin reiniciar. Para
  medir BER del orden de 10⁻⁴ conviene llevarla a 10⁶ bits.

La BER solo cuenta las tramas que se detectaron: con SNR baja primero se
pierden tramas enteras, así que para el informe hay que reportar también la
fracción de tramas perdidas.

### Simulación del enlace con S&C
`TransceptorSimulado_S&C.grc` es el transceptor con S&C con el canal de
`TransceptorSimulado.grc` en lugar de los Plutos:

*Tag Gate* → retardo de arranque (437 muestras) → multicamino
`[1, 0.2, 0.3j, 0.1]` → CFO (slider, ±50 kHz) → ruido AWGN (slider) → ganancia
del receptor. También mide el EVM de la constelación recibida.

El *Tag Gate* borra las etiquetas que salen del TX, como pasa en el aire. Sin
él, la etiqueta `packet_len = 880` que pone el prefijador cíclico llegaba al
parser, que calculaba `frame_len = 74` y hacía caer el demux.

| Ruido (`noise_amp`) | CFO | Tramas recibidas | BER | EVM |
|---|---|---|---|---|
| 0,025 | 0 a ±45 kHz | todas | ~0 | 11–13 % |
| 0,04 | 8 kHz | todas | 3,6·10⁻⁴ | 18 % |
| 0,06 | 5 kHz | ~1 % | 1,4·10⁻² | 27 % |
| ≥ 0,1 | — | ninguna | — | — |

Con ruido alto el S&C deja de detectar tramas porque la métrica no supera el
umbral de 0,9. Bajar el umbral mejora la detección, pero en una prueba con 0,7
se perdieron tramas incluso con buena SNR, así que queda en 0,9.
![Simulación con S&C](Screenshots/261209142500_TransceptorSimulado_SC.png)

### Bloqueos de la interfaz
Un sink de Qt con varias entradas necesita datos en todas para avanzar. Si una
entrada viene del TX y otra del RX, cuando el RX deja de producir (mucho ruido,
sin enlace) el sink deja de consumir la entrada del TX, se llena el buffer y el
transmisor queda frenado para siempre. Para evitarlo:
- La constelación de referencia sale de `dato_ref` (repack + encoder), no del TX.
- En `Transceptor_SDR.grc` el espectro TX y el espectro RX son dos sinks
  separados. Así, si el RX se atrasa (por ejemplo, el S&C disparándose sin
  parar con la fuga de portadora cuando no hay enlace), el TX sigue
  transmitiendo a 1 MS/s.
- *Entrada vs Salida* se dispara con la etiqueta `packet_len` del dato
  recuperado.

### Cómo probarlo con los Plutos
1. Verificar las URIs: el *Pluto Sink* (TX) usa `ip:192.168.39.194` y el
   *Pluto Source* (RX) `ip:192.168.36.67`. Con `iio_info -s` se listan los
   Plutos conectados.
2. Primero enlace cableado con atenuador de 30–40 dB; después inalámbrico a
   corta distancia.
3. Mantener `gain_tx` en 0,3 o menos: con el PAPR de OFDM, valores más altos
   recortan en el Pluto.
4. El enlace anda cuando el *Espectro RX* muestra una meseta como la del TX, la
   constelación tiene 4 nubes y la BER se mueve.

## Etapa 4: Testbench automático
`testbench/testbench_ofdm.py` corre `TransceptorSimulado_S&C.grc` y
`Transceptor_SDR.grc` sin GUI y mide BER (alineada por `packet_num`), bits
comparados, errores, tramas perdidas, EVM y constelaciones antes y después del
ecualizador para QPSK y 16-QAM. Instrucciones en `testbench/README.md`, inventario
de mediciones en `MEDICIONES.md` y resultados en `resultados/sim` y
`resultados/diag`.

Hallazgos de la simulación (canal multicamino + AWGN, CFO 0, 2000 tramas por punto):
- Se pierde entre 4 y 8 % de las tramas aun sin ruido: las tramas van pegadas y
  cuando el disparo del S&C se adelanta una muestra el demux ya está cortando la
  trama anterior. Con 20 muestras de silencio entre tramas (`burst_shaper`) las
  pérdidas son 0.
- QPSK llega a BER 10⁻³ con Es/N0 ≈ 16,8 dB y 16-QAM con ≈ 25,6 dB: unos 4,4 y
  6,5 dB peor que la teoría con canal conocido.
- Después del S&C queda un CFO residual de ~70–80 Hz rms. El `simpledfe` lo
  sigue en QPSK, pero en 16-QAM el EVM crece a lo largo de la trama.

### Pendiente
- Prueba con los Plutos (cableada e inalámbrica).
- Etapa 4: curva de BER vs SNR contra la teórica de QPSK y comparación con
  16-QAM (`bps = 4`). Para barrer ganancia con los Plutos hay que pasar el RX
  de `slow_attack` a ganancia manual.
