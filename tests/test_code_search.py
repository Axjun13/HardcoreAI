"""Phase 4: search the project's code by meaning."""

from __future__ import annotations

import pytest

from agent import code_search
from agent.code_index import index_for

FILES = {
    "src/main.c": {"language": "c", "content": """#include "button.h"
#include "uart.h"
#define LED_PIN 13

static int counter;

int main(void) {
    uart_init(115200);
    for (;;) {
        if (button_pressed()) counter++;
    }
}
"""},
    "src/button.c": {"language": "c", "content": """#include "button.h"
static unsigned last_change_ms;

// Ignore bounces: the level must stay stable for 20 ms.
int button_pressed(void) {
    unsigned now = HAL_GetTick();
    if (now - last_change_ms < 20) return 0;
    last_change_ms = now;
    return HAL_GPIO_ReadPin(GPIOA, GPIO_PIN_0) == GPIO_PIN_RESET;
}
"""},
    "src/uart.c": {"language": "c", "content": """#include "uart.h"
UART_HandleTypeDef huart1;

void uart_init(unsigned baud) {
    huart1.Instance = USART1;
    huart1.Init.BaudRate = baud;
    HAL_UART_Init(&huart1);
}

void USART1_IRQHandler(void) {
    HAL_UART_IRQHandler(&huart1);
}
"""},
}


def test_chunks_follow_functions_and_keep_comments():
    chunks = code_search.chunk_project(index_for(FILES))
    titles = [(c.path, c.title) for c in chunks]
    assert any(t.startswith("int button_pressed") for _p, t in titles)
    button = next(c for c in chunks if c.title.startswith("int button_pressed"))
    assert button.text.startswith("// Ignore bounces") and button.start == 4
    assert any(t == "src/uart.c (top of file)" for _p, t in titles)
    assert all(c.end >= c.start for c in chunks)


def test_keyword_search_without_model():
    results = code_search.search(FILES, "uart interrupt handler", embed=False)
    assert results and results[0][0].title.startswith("void USART1_IRQHandler")
    text = code_search.render(results, "uart interrupt handler")
    assert "src/uart.c:" in text
    assert code_search.search(FILES, "", embed=False) == []
    assert "No code" in code_search.render([], "zzz")


def test_meaning_search_with_fake_embeddings(monkeypatch):
    def fake(texts, query=False):
        return [[1.0, 0.0] if ("bounce" in t.lower() or "debounce" in t.lower()) else [0.0, 1.0] for t in texts]

    monkeypatch.setattr(code_search, "_embed", fake)
    code_search._EMBED_CACHE.clear()
    results = code_search.search(FILES, "where is the debounce", k=3)
    assert results[0][0].title.startswith("int button_pressed")
    cached = len(code_search._EMBED_CACHE)
    code_search.search(FILES, "where is the debounce", k=3)
    assert len(code_search._EMBED_CACHE) == cached  # nothing re-embedded


def test_embedding_failure_falls_back_to_keywords(monkeypatch):
    def broken(texts, query=False):
        raise RuntimeError("no model")

    monkeypatch.setattr(code_search, "_embed", broken)
    code_search._EMBED_CACHE.clear()
    results = code_search.search(FILES, "uart init baud")
    assert results and results[0][0].title.startswith("void uart_init")


@pytest.mark.skipif(True, reason="real-model check is run by hand")
def test_real_model():  # pragma: no cover
    assert code_search.search(FILES, "where do we ignore switch bounce")[0][0].title.startswith("int button_pressed")
