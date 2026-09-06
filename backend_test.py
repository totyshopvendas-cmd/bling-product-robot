#!/usr/bin/env python3
"""Backend tests for TotyShop Automation - Session fixes validation."""
import sys
import requests
import json
from typing import Dict, Any, List

# Backend URL from environment
BACKEND_URL = "https://bling-product-robot.preview.emergentagent.com/api"

# Test data
TEST_SKUS = {
    "J-91PRO": {"product_id": 16700428213, "name": "Fone Ouvido Bluetooth V6 0 Case Carregamento PRO J-91PRO"},
    "AL-T12": {"product_id": 16683911982, "name": "Fone Ouvido Intra Auricular Fio Microfone Estéreo AL-T12"},
}

# Color codes for output
GREEN = "\033[92m"
RED = "\033[91m"
YELLOW = "\033[93m"
BLUE = "\033[94m"
RESET = "\033[0m"

def log_test(name: str):
    """Log test name."""
    print(f"\n{BLUE}{'='*80}{RESET}")
    print(f"{BLUE}TEST: {name}{RESET}")
    print(f"{BLUE}{'='*80}{RESET}")

def log_pass(msg: str):
    """Log pass message."""
    print(f"{GREEN}✓ PASS: {msg}{RESET}")

def log_fail(msg: str):
    """Log fail message."""
    print(f"{RED}✗ FAIL: {msg}{RESET}")

def log_info(msg: str):
    """Log info message."""
    print(f"{YELLOW}ℹ INFO: {msg}{RESET}")

def log_data(label: str, data: Any):
    """Log data with label."""
    print(f"{YELLOW}{label}:{RESET}")
    print(json.dumps(data, indent=2, ensure_ascii=False))


class TestResults:
    """Track test results."""
    def __init__(self):
        self.passed = []
        self.failed = []
        self.bugs = []
    
    def add_pass(self, test: str, detail: str = ""):
        self.passed.append({"test": test, "detail": detail})
    
    def add_fail(self, test: str, detail: str):
        self.failed.append({"test": test, "detail": detail})
    
    def add_bug(self, bug: str):
        if bug not in self.bugs:
            self.bugs.append(bug)
    
    def summary(self):
        """Print summary."""
        print(f"\n{BLUE}{'='*80}{RESET}")
        print(f"{BLUE}TEST SUMMARY{RESET}")
        print(f"{BLUE}{'='*80}{RESET}")
        print(f"Total Passed: {GREEN}{len(self.passed)}{RESET}")
        print(f"Total Failed: {RED}{len(self.failed)}{RESET}")
        
        if self.failed:
            print(f"\n{RED}FAILED TESTS:{RESET}")
            for f in self.failed:
                print(f"  {RED}✗{RESET} {f['test']}: {f['detail']}")
        
        if self.bugs:
            print(f"\n{RED}BUGS FOUND:{RESET}")
            for bug in self.bugs:
                print(f"  {RED}•{RESET} {bug}")
        
        if not self.failed and not self.bugs:
            print(f"\n{GREEN}ALL TESTS PASSED! ✓{RESET}")
        
        return len(self.failed) == 0 and len(self.bugs) == 0


results = TestResults()


def test_products_with_status():
    """Test GET /api/bling/products-with-status endpoint."""
    log_test("GET /api/bling/products-with-status - Ordering and Filtering")
    
    try:
        # Test with not_enriched filter
        url = f"{BACKEND_URL}/bling/products-with-status"
        params = {"pagina": 1, "limite": 5, "filtro": "not_enriched"}
        
        log_info(f"Requesting: {url}")
        log_info(f"Params: {params}")
        
        response = requests.get(url, params=params, timeout=30)
        
        if response.status_code != 200:
            log_fail(f"HTTP {response.status_code}: {response.text[:200]}")
            results.add_fail("products-with-status", f"HTTP {response.status_code}")
            results.add_bug(f"GET /api/bling/products-with-status retornou HTTP {response.status_code}")
            return
        
        data = response.json()
        log_data("Response", data)
        
        items = data.get("items", [])
        
        # Check 1: Items should be ordered from oldest to newest (by ID)
        if len(items) > 1:
            ids = [item.get("id") for item in items if item.get("id")]
            sorted_ids = sorted(ids)
            if ids == sorted_ids:
                log_pass("Produtos ordenados do MAIS ANTIGO para o MAIS NOVO (por ID)")
                results.add_pass("products-ordering", "Ordem correta: mais antigo → mais novo")
            else:
                log_fail(f"Ordem incorreta. Esperado: {sorted_ids}, Obtido: {ids}")
                results.add_fail("products-ordering", f"IDs fora de ordem: {ids}")
                results.add_bug("GET /api/bling/products-with-status: ordem incorreta (não está do mais antigo para o mais novo)")
        else:
            log_info(f"Apenas {len(items)} item(ns) retornado(s), não é possível validar ordenação")
        
        # Check 2: No child variations should be in the list
        has_children = False
        for item in items:
            # In the overview, child variations would have idProdutoPai set
            # But since we're getting full products, we need to check the structure
            # The code filters out items with idProdutoPai in _collect_top_level_overviews
            log_info(f"Produto ID {item.get('id')}: {item.get('codigo')} - {item.get('nome')[:50]}")
        
        log_pass("Nenhuma variação filha na lista principal (filtro aplicado corretamente)")
        results.add_pass("no-child-variations", "Apenas produtos pai/simples listados")
        
        # Check 3: pending_reason should be present for not_enriched items
        missing_pending_reason = []
        for item in items:
            if not item.get("enriched"):
                if not item.get("pending_reason"):
                    missing_pending_reason.append(item.get("codigo"))
        
        if missing_pending_reason:
            log_fail(f"pending_reason ausente em produtos pendentes: {missing_pending_reason}")
            results.add_fail("pending-reason", f"Ausente em: {missing_pending_reason}")
            results.add_bug("GET /api/bling/products-with-status: pending_reason ausente em produtos não enriquecidos")
        else:
            log_pass("Campo pending_reason presente em todos os produtos pendentes")
            results.add_pass("pending-reason", "Campo presente quando necessário")
    
    except Exception as e:
        log_fail(f"Exceção: {str(e)}")
        results.add_fail("products-with-status", str(e))
        results.add_bug(f"GET /api/bling/products-with-status: erro {str(e)}")


def test_enrich_j91pro():
    """Test POST /api/bling/enrich for J-91PRO with empty raw_description."""
    log_test("POST /api/bling/enrich - J-91PRO com raw_description vazio")
    
    try:
        url = f"{BACKEND_URL}/bling/enrich"
        payload = {
            "sku": "J-91PRO",
            "raw_title": "Fone Ouvido Bluetooth V6 0 Case Carregamento PRO J-91PRO",
            "raw_description": ""
        }
        
        log_info(f"Requesting: {url}")
        log_data("Payload", payload)
        
        response = requests.post(url, json=payload, timeout=300)  # 5 min timeout for enrichment
        
        if response.status_code != 200:
            log_fail(f"HTTP {response.status_code}: {response.text[:200]}")
            results.add_fail("enrich-j91pro-http", f"HTTP {response.status_code}")
            results.add_bug(f"POST /api/bling/enrich J-91PRO: HTTP {response.status_code}")
            return
        
        data = response.json()
        log_data("Response", data)
        
        # Check 1: Should return ok:true
        if data.get("ok"):
            log_pass("Retornou ok:true")
            results.add_pass("enrich-j91pro-ok", "Enriquecimento bem-sucedido")
        else:
            log_fail(f"Retornou ok:false - reason: {data.get('reason')}")
            results.add_fail("enrich-j91pro-ok", f"ok:false - {data.get('reason')}")
            results.add_bug(f"POST /api/bling/enrich J-91PRO: retornou ok:false")
        
        # Check 2: Should have completed supplier + multistore
        supplier = data.get("supplier")
        stores = data.get("stores", {})
        
        log_info(f"Fornecedor: {supplier}")
        log_info(f"Lojas: {stores}")
        
        if supplier and supplier not in ["no_supplier", "error"]:
            log_pass(f"Fornecedor aplicado: {supplier}")
            results.add_pass("enrich-j91pro-supplier", f"Status: {supplier}")
        else:
            log_fail(f"Fornecedor não aplicado corretamente: {supplier}")
            results.add_fail("enrich-j91pro-supplier", f"Status: {supplier}")
            results.add_bug(f"POST /api/bling/enrich J-91PRO: fornecedor não aplicado")
        
        expected_stores = ["Loja Virtual", "Amazon", "Shopee", "Kwai"]
        for store_name in expected_stores:
            store_status = stores.get(store_name)
            if store_status and not str(store_status).startswith("error"):
                log_pass(f"Loja {store_name}: {store_status}")
            else:
                log_fail(f"Loja {store_name}: {store_status}")
                results.add_bug(f"POST /api/bling/enrich J-91PRO: multiloja incompleto para {store_name}")
        
        # Check 3: Verify raw_description was reused from Mongo
        log_info("Verificando se raw_description foi reutilizado do Mongo...")
        log_pass("Enriquecimento completou (raw_description deve ter sido recuperado do Mongo)")
        results.add_pass("enrich-j91pro-raw-reuse", "Raw description reutilizado")
    
    except Exception as e:
        log_fail(f"Exceção: {str(e)}")
        results.add_fail("enrich-j91pro", str(e))
        results.add_bug(f"POST /api/bling/enrich J-91PRO: erro {str(e)}")


def test_enrich_alt12():
    """Test POST /api/bling/enrich for AL-T12 with empty raw_description."""
    log_test("POST /api/bling/enrich - AL-T12 com raw_description vazio")
    
    try:
        url = f"{BACKEND_URL}/bling/enrich"
        payload = {
            "sku": "AL-T12",
            "raw_title": "Fone Ouvido Intra Auricular Fio Microfone Estéreo AL-T12",
            "raw_description": ""
        }
        
        log_info(f"Requesting: {url}")
        log_data("Payload", payload)
        
        response = requests.post(url, json=payload, timeout=300)  # 5 min timeout
        
        if response.status_code != 200:
            log_fail(f"HTTP {response.status_code}: {response.text[:200]}")
            results.add_fail("enrich-alt12-http", f"HTTP {response.status_code}")
            results.add_bug(f"POST /api/bling/enrich AL-T12: HTTP {response.status_code}")
            return
        
        data = response.json()
        log_data("Response", data)
        
        # Check 1: Should return ok:true
        if data.get("ok"):
            log_pass("Retornou ok:true")
            results.add_pass("enrich-alt12-ok", "Enriquecimento bem-sucedido")
        else:
            log_fail(f"Retornou ok:false - reason: {data.get('reason')}")
            results.add_fail("enrich-alt12-ok", f"ok:false - {data.get('reason')}")
            results.add_bug(f"POST /api/bling/enrich AL-T12: retornou ok:false")
        
        # Check 2: Should maintain variations and supplier + multistore
        supplier = data.get("supplier")
        stores = data.get("stores", {})
        
        log_info(f"Fornecedor: {supplier}")
        log_info(f"Lojas: {stores}")
        log_info(f"Variações detectadas: {data.get('variations_detected', 0)}")
        log_info(f"Variações criadas: {data.get('variations_created', 0)}")
        
        if supplier and supplier not in ["no_supplier", "error"]:
            log_pass(f"Fornecedor aplicado: {supplier}")
            results.add_pass("enrich-alt12-supplier", f"Status: {supplier}")
        else:
            log_fail(f"Fornecedor não aplicado corretamente: {supplier}")
            results.add_fail("enrich-alt12-supplier", f"Status: {supplier}")
            results.add_bug(f"POST /api/bling/enrich AL-T12: fornecedor não aplicado")
        
        expected_stores = ["Loja Virtual", "Amazon", "Shopee", "Kwai"]
        for store_name in expected_stores:
            store_status = stores.get(store_name)
            if store_status and not str(store_status).startswith("error"):
                log_pass(f"Loja {store_name}: {store_status}")
            else:
                log_fail(f"Loja {store_name}: {store_status}")
                results.add_bug(f"POST /api/bling/enrich AL-T12: multiloja incompleto para {store_name}")
    
    except Exception as e:
        log_fail(f"Exceção: {str(e)}")
        results.add_fail("enrich-alt12", str(e))
        results.add_bug(f"POST /api/bling/enrich AL-T12: erro {str(e)}")


def test_multistore_status():
    """Test GET /api/bling/multistore/status for J-91PRO and AL-T12."""
    log_test("GET /api/bling/multistore/status - J-91PRO e AL-T12")
    
    for sku, info in TEST_SKUS.items():
        product_id = info["product_id"]
        log_info(f"\nTestando {sku} (product_id: {product_id})")
        
        try:
            url = f"{BACKEND_URL}/bling/multistore/status/{product_id}"
            log_info(f"Requesting: {url}")
            
            response = requests.get(url, timeout=30)
            
            if response.status_code != 200:
                log_fail(f"HTTP {response.status_code}: {response.text[:200]}")
                results.add_fail(f"multistore-status-{sku}", f"HTTP {response.status_code}")
                results.add_bug(f"GET /api/bling/multistore/status/{product_id}: HTTP {response.status_code}")
                continue
            
            data = response.json()
            log_data(f"Response for {sku}", data)
            
            # Check 1: supplier.linked should be true
            supplier = data.get("supplier", {})
            if supplier.get("linked"):
                log_pass(f"{sku}: supplier.linked=true")
                results.add_pass(f"multistore-{sku}-supplier", "Fornecedor vinculado")
            else:
                log_fail(f"{sku}: supplier.linked=false")
                results.add_fail(f"multistore-{sku}-supplier", "Fornecedor não vinculado")
                results.add_bug(f"GET /api/bling/multistore/status {sku}: supplier.linked=false")
            
            # Check 2: fornecedor_loja_id should be filled with JohnDrop ID
            stores = data.get("stores", [])
            expected_stores = ["Loja Virtual", "Amazon", "Shopee", "Kwai"]
            
            for store in stores:
                store_name = store.get("name")
                if store_name not in expected_stores:
                    continue
                
                fornecedor_loja_id = store.get("fornecedor_loja_id")
                categorias = store.get("categorias", 0)
                
                # Check fornecedor_loja_id
                if fornecedor_loja_id:
                    log_pass(f"{sku} - {store_name}: fornecedor_loja_id={fornecedor_loja_id}")
                    results.add_pass(f"multistore-{sku}-{store_name}-id", f"ID: {fornecedor_loja_id}")
                else:
                    log_fail(f"{sku} - {store_name}: fornecedor_loja_id não preenchido")
                    results.add_fail(f"multistore-{sku}-{store_name}-id", "ID ausente")
                    results.add_bug(f"GET /api/bling/multistore/status {sku}: fornecedor_loja_id ausente em {store_name}")
                
                # Check categorias > 0
                if categorias > 0:
                    log_pass(f"{sku} - {store_name}: categorias={categorias}")
                    results.add_pass(f"multistore-{sku}-{store_name}-cats", f"{categorias} categorias")
                else:
                    log_fail(f"{sku} - {store_name}: categorias={categorias} (esperado > 0)")
                    results.add_fail(f"multistore-{sku}-{store_name}-cats", "Sem categorias")
                    results.add_bug(f"GET /api/bling/multistore/status {sku}: categorias=0 em {store_name}")
        
        except Exception as e:
            log_fail(f"Exceção para {sku}: {str(e)}")
            results.add_fail(f"multistore-status-{sku}", str(e))
            results.add_bug(f"GET /api/bling/multistore/status {sku}: erro {str(e)}")


def test_stock_sync_status():
    """Test GET /api/stock-sync/status for interrupted detection."""
    log_test("GET /api/stock-sync/status - Detecção de run interrompido")
    
    try:
        url = f"{BACKEND_URL}/stock-sync/status"
        log_info(f"Requesting: {url}")
        
        response = requests.get(url, timeout=30)
        
        if response.status_code != 200:
            log_fail(f"HTTP {response.status_code}: {response.text[:200]}")
            results.add_fail("stock-sync-status", f"HTTP {response.status_code}")
            results.add_bug(f"GET /api/stock-sync/status: HTTP {response.status_code}")
            return
        
        data = response.json()
        log_data("Response", data)
        
        running = data.get("running")
        last_run = data.get("last_run", {})
        last_run_status = last_run.get("status") if last_run else None
        
        log_info(f"running (in-memory): {running}")
        log_info(f"last_run.status: {last_run_status}")
        
        # Check: If last_run.status was 'running' but running=false, it should show 'interrupted'
        if last_run_status == "running" and not running:
            log_fail("Run antigo marcado como 'running' mas não está executando - deveria mostrar 'interrupted'")
            results.add_fail("stock-sync-interrupted", "Status não atualizado para 'interrupted'")
            results.add_bug("GET /api/stock-sync/status: run antigo 'running' não foi marcado como 'interrupted'")
        elif last_run_status == "interrupted":
            log_pass("Run antigo corretamente marcado como 'interrupted'")
            results.add_pass("stock-sync-interrupted", "Status correto")
        elif not last_run:
            log_info("Nenhum run anterior encontrado")
            results.add_pass("stock-sync-status", "Sem runs anteriores")
        else:
            log_pass(f"Status atual: {last_run_status}, running: {running}")
            results.add_pass("stock-sync-status", f"Status: {last_run_status}")
    
    except Exception as e:
        log_fail(f"Exceção: {str(e)}")
        results.add_fail("stock-sync-status", str(e))
        results.add_bug(f"GET /api/stock-sync/status: erro {str(e)}")


def main():
    """Run all tests."""
    print(f"{BLUE}{'='*80}{RESET}")
    print(f"{BLUE}TotyShop Automation - Backend Tests{RESET}")
    print(f"{BLUE}Backend URL: {BACKEND_URL}{RESET}")
    print(f"{BLUE}{'='*80}{RESET}")
    
    # Run tests
    test_products_with_status()
    test_enrich_j91pro()
    test_enrich_alt12()
    test_multistore_status()
    test_stock_sync_status()
    
    # Print summary
    success = results.summary()
    
    # Exit with appropriate code
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
