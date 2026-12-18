from pathlib import Path
import time
import json
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import sidrapy

TABELA = "6588"
UF_CODIGO = "29"  # Bahia
VARIAVEIS = "109,35"  # 109 = Área plantada | 35 = Produção
TAMANHO_LOTE = 24  # Meses por pedido para evitar limites da API
PASTA_SAIDA = Path("saida")
CACHE_META = PASTA_SAIDA / f"cache_meta_{TABELA}.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; SIDRA-Updater/1.0)",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
}


def criar_sessao_http() -> requests.Session:
    """Cria uma sessão com retry/backoff para erros temporários e bloqueios leves."""
    retry = Retry(
        total=4,
        backoff_factor=2,  # 2s, 4s, 8s, 16s
        status_forcelist=[403, 408, 429, 500, 502, 503, 504],
        allowed_methods=["GET"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session = requests.Session()
    session.headers.update(HEADERS)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def obter_metadados_6588() -> tuple[dict[str, str], list[str]]:
    """Obtém classificações e todos os períodos disponíveis na tabela."""
    url_meta = f"https://servicodados.ibge.gov.br/api/v3/agregados/{TABELA}/metadados"
    url_periodos = f"https://servicodados.ibge.gov.br/api/v3/agregados/{TABELA}/periodos"

    session = criar_sessao_http()

    try:
        resp_meta = session.get(url_meta, timeout=30)
        resp_meta.raise_for_status()
        meta = resp_meta.json()

        resp_per = session.get(url_periodos, timeout=30)
        resp_per.raise_for_status()
        periodos = [str(p["id"]) for p in resp_per.json()]

        classificacoes = {
            str(item["id"]): "all" for item in meta.get("classificacoes", [])
        }

        # Guarda cache local para usar como fallback se a API bloquear o runner
        PASTA_SAIDA.mkdir(parents=True, exist_ok=True)
        CACHE_META.write_text(
            json.dumps({"classificacoes": classificacoes, "periodos": periodos}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return classificacoes, periodos

    except requests.HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 403 and CACHE_META.exists():
            print("Aviso: 403 no IBGE; a usar cache local de metadados/períodos.")
            cached = json.loads(CACHE_META.read_text(encoding="utf-8"))
            return cached["classificacoes"], cached["periodos"]
        raise
    finally:
        session.close()


def baixar_serie_completa() -> pd.DataFrame:
    classificacoes, periodos = obter_metadados_6588()
    print(f"Total de períodos encontrados: {len(periodos)}")
    print("Classificações:", classificacoes)

    partes = []
    for i in range(0, len(periodos), TAMANHO_LOTE):
        lote = periodos[i : i + TAMANHO_LOTE]
        periodo_str = ",".join(lote)
        print(f"A transferir {lote[0]} até {lote[-1]}...")

        dados = sidrapy.get_table(
            table_code=TABELA,
            territorial_level="3",
            ibge_territorial_code=UF_CODIGO,
            variable=VARIAVEIS,
            period=periodo_str,
            classifications=classificacoes if classificacoes else None,
            header="n",
            format="list",
        )

        if dados:
            partes.append(pd.DataFrame(dados))

        time.sleep(0.5)

    df = pd.concat(partes, ignore_index=True)

    if "V" in df.columns:
        df["V"] = pd.to_numeric(df["V"], errors="coerce")

    return df


def exportar_arquivos(df: pd.DataFrame, pasta: Path, prefixo: str) -> None:
    """Exporta o DataFrame para XLSX, CSV, JSON e TSV."""
    pasta.mkdir(parents=True, exist_ok=True)

    arq_xlsx = pasta / f"{prefixo}.xlsx"
    arq_csv = pasta / f"{prefixo}.csv"
    arq_json = pasta / f"{prefixo}.json"
    arq_tsv = pasta / f"{prefixo}.tsv"

    df.to_excel(arq_xlsx, index=False, sheet_name=f"Bahia_{TABELA}")
    df.to_csv(arq_csv, index=False, sep=",", decimal=".", encoding="utf-8-sig")
    df.to_json(arq_json, orient="records", force_ascii=False, indent=2)
    df.to_csv(arq_tsv, sep="\t", index=False, encoding="utf-8-sig")

    print(f"Ficheiros gerados com sucesso em {pasta.resolve()}:")
    print(f"  - {arq_xlsx.name}")
    print(f"  - {arq_csv.name}")
    print(f"  - {arq_json.name}")
    print(f"  - {arq_tsv.name}")


if __name__ == "__main__":
    df_historico = baixar_serie_completa()
    prefixo = f"SIDRA_bahia_{TABELA}_serie_completa"
    exportar_arquivos(df_historico, PASTA_SAIDA, prefixo)
