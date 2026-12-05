import concurrent.futures
import os
import statistics
import time
import urllib.error
import urllib.request

BASE_URL = os.environ.get('BENCH_URL', 'http://127.0.0.1:8000').rstrip('/')
ENDPOINT = f'{BASE_URL}/login-admin/'
TOTAL_REQUESTS = 60
CONCURRENCY = 10


def hacer_request(_):
    t0 = time.perf_counter()
    req = urllib.request.Request(ENDPOINT, method='GET')
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
            code = resp.status
    except urllib.error.HTTPError as e:
        code = e.code
    except Exception:
        code = 0
    ms = (time.perf_counter() - t0) * 1000
    return code, ms


def percentil(valores, p):
    ordenados = sorted(valores)
    idx = min(len(ordenados) - 1, max(0, int(round((p / 100.0) * (len(ordenados) - 1)))))
    return ordenados[idx]


if __name__ == '__main__':
    t_inicio = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
        resultados = list(pool.map(hacer_request, range(TOTAL_REQUESTS)))
    duracion_s = time.perf_counter() - t_inicio

    codigos = [c for c, _ in resultados]
    tiempos = [ms for _, ms in resultados]
    ok_2xx_3xx = sum(1 for c in codigos if 200 <= c < 400)
    err_5xx = sum(1 for c in codigos if c >= 500 or c == 0)

    print(f'Target: {ENDPOINT}')
    print(f'Requests: {TOTAL_REQUESTS} | Concurrencia: {CONCURRENCY} | Tiempo total: {duracion_s:.2f} s')
    print(f'Throughput: {TOTAL_REQUESTS / duracion_s:.1f} req/s')
    print(f'OK (2xx/3xx): {ok_2xx_3xx} | Errores (5xx/red): {err_5xx}')
    print(f'p50: {percentil(tiempos, 50):.1f} ms | p95: {percentil(tiempos, 95):.1f} ms | p99: {percentil(tiempos, 99):.1f} ms')