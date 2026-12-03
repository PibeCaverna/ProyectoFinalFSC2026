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
