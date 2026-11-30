# Gota: paquete para Tiny Tapeout GF (tile B)

Bandera de fuga de agua para un medidor con salida de pulsos. Divide el día en 96 intervalos de
15 minutos y cuenta en cuántos hubo flujo: 96 de 96 es fuga continua; de 50 a 95, fuga intermitente.
Es el criterio de los registros comerciales de medidores. Diseño didáctico para el IEEE Open Silicon
Bootcamp 2026: no distingue una fuga de un consumo continuo legítimo, como un aire lavado con flotador.

## Qué trae

| Archivo | Va en el repositorio como | Qué es |
|---|---|---|
| `src/project.v` | `src/project.v` | RTL en Verilog, un solo módulo |
| `src/config.json` | `src/config.json` | Configuración de la plantilla; solo cambia `CLOCK_PERIOD` de 20 a 100 ns |
| `info.yaml` | `info.yaml` | Título, reloj de 32768 Hz, 1x1, nombres de pines |
| `docs/info.md` | `docs/info.md` | Documentación pública, en inglés |
| `test/test.py` | `test/test.py` | 19 pruebas cocotb |
| `test/tb.v` | `test/tb.v` | Banco de pruebas; guarda solo las señales de los pines, sin el reloj |

`test/Makefile` y `test/requirements.txt` son los de la plantilla, sin cambios.

## Pasos

1. Crea un repositorio público con **Use this template** desde
   https://github.com/TinyTapeout/ttgf-verilog-template
2. En **Settings → Pages → Source** elige **GitHub Actions**.
3. Sustituye los archivos de la tabla por los de este paquete.
4. Cambia el nombre del módulo por uno único que incluya tu usuario de GitHub. Aparece en cuatro
   archivos: `src/project.v`, `test/tb.v`, `info.yaml` y `docs/info.md`. En Linux o macOS:

   ```
   grep -rl tt_um_alan16523_gota . | xargs sed -i 's/tt_um_utcj_gota/tt_um_TUUSUARIO_gota/g'
   ```

5. Pon el nombre de tu equipo en `author` (info.yaml) y en la cabecera de `project.v`.
6. Haz commit. En la pestaña **Actions** deben quedar en verde `test`, `docs` y `gds`.

## Qué revisar en Actions

- `test`: 19 pruebas, todas PASS (unos 5 minutos).
- `gds` → `gl_test`: 16 PASS y 3 SKIP. Las tres omitidas son las dos más lentas y la que escribe
  registros internos.
- `gds` → resumen de síntesis: 171 flip-flops.
- `gds` → utilización: del orden de 50 %. Por debajo de 70 % está bien.
- `gds` → `precheck`: verde.

Si `gds` falla por densidad (`GPL-0302`), sube `PL_TARGET_DENSITY_PCT` a 70 en `src/config.json`.

## Correrlo en tu computadora

```
sudo apt-get install iverilog
pip install cocotb==2.1.0 pytest
cd test && make
```

## Resultados obtenidos antes de entregar (25-nov-2026)

- Verilator `--lint-only -Wall -Wno-DECLFILENAME`: sin avisos.
- cocotb 2.1 + Icarus sobre el RTL: 19 de 19 pruebas. Incluyen 360 intervalos aleatorios contra un
  modelo en Python y un pulso que llega justo en el ciclo que cierra un intervalo.
- Síntesis con Yosys 0.71 sobre `gf180mcu_fd_sc_mcu7t5v0` a 3.3 V: 524 celdas, 171 flip-flops,
  19,807 µm² (38.1 % del núcleo de un tile 1x1).
- Simulación a nivel de compuertas de esa síntesis: 16 pruebas pasan, 3 omitidas a propósito.
- Revisión independiente. Encontró un error real, ya corregido: `CLEAR` no liberaba la orden de
  cierre si el agua seguía corriendo. También encontró 7 funciones que las pruebas no vigilaban;
  se añadieron 6 pruebas. Con la versión final, las pruebas detectan los 29 mutantes ensayados
  (un error deliberado en cada uno).
- Flujo físico local, equivalente al oficial pero no idéntico (OpenLane 1 con el PDK gf180mcuC en
  lugar de LibreLane 3.0.14 con gf180mcuD): GDS completo en el tile 1x1. 171 flip-flops, 705 celdas
  funcionales, 49.5 % de utilización, 0 violaciones de ruteo, 0 de DRC (Magic y las reglas de GF en
  KLayout), LVS limpio, 0 antenas. Holgura de setup de +68.7 ns o más y de hold de +0.19 ns o más en
  las tres esquinas. Seis pines pasan el límite de slew (3.03 ns contra 3.00) solo en la esquina
  lenta; LibreLane lo reporta como aviso.
- Simulación de compuertas del netlist final de ese flujo (con buffers y árbol de reloj):
  16 pruebas pasan, 3 omitidas a propósito.
- **El GDS que se fabrica lo genera GitHub Actions.** El flujo local dice que el diseño cabe y
  cierra; no sustituye al oficial.

Licencia: Apache-2.0, igual que la plantilla.
