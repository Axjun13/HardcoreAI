"""Phase 4: project code index."""

from __future__ import annotations

from agent.code_index import CodeIndex, index_for

HEADER = '''#ifndef APP_H
#define APP_H
#include <stdint.h>
#define LED_PIN GPIO_PIN_13
#define MAX(a, b) ((a) > (b) ? (a) : (b))
#ifdef __cplusplus
extern "C" {
#endif
typedef struct {
  uint8_t id;   /* comment { not a brace } */
  float temp;
} sensor_t;
typedef enum { MODE_IDLE, MODE_RUN } mode_t;
typedef void (*callback_t)(int);
struct packet { uint8_t len; };
void app_init(void);
int app_read(sensor_t *s,
             uint32_t timeout);
extern volatile uint32_t ticks;
#ifdef __cplusplus
}
#endif
#endif
'''

SOURCE = '''#include "app.h"
static uint8_t buf[4] = {0}, count;
volatile uint32_t ticks;
const char *name = "x; y { }";
// void fake(void) {}
static void helper(int x)
{
    if (x) { buf[0] = 1; }
}
void app_init(void) {
    helper(1);
    for (int i = 0; i < 4; i++) { buf[i] = i; }
}
int app_read(sensor_t *s,
             uint32_t timeout)
{
    s->temp = 1.0f; app_init();
    return 0;
}
void SysTick_Handler(void) { ticks++; }
'''


def _index():
    return CodeIndex({"include/app.h": HEADER, "src/main.c": SOURCE, "README.md": "void not_code(void) {}"})


def _kinds(idx):
    return {(s.name, s.kind, s.path, s.line) for s in idx.symbols}


def test_scanner_finds_definitions_with_lines():
    found = _kinds(_index())
    expected = {
        ("LED_PIN", "macro", "include/app.h", 4),
        ("MAX", "macro", "include/app.h", 5),
        ("sensor_t", "typedef", "include/app.h", 9),
        ("mode_t", "typedef", "include/app.h", 13),
        ("callback_t", "typedef", "include/app.h", 14),
        ("packet", "struct", "include/app.h", 15),
        ("app_init", "prototype", "include/app.h", 16),
        ("app_read", "prototype", "include/app.h", 17),
        ("ticks", "variable", "include/app.h", 19),
        ("buf", "variable", "src/main.c", 2),
        ("count", "variable", "src/main.c", 2),
        ("ticks", "variable", "src/main.c", 3),
        ("helper", "function", "src/main.c", 6),
        ("app_init", "function", "src/main.c", 10),
        ("app_read", "function", "src/main.c", 14),
        ("SysTick_Handler", "function", "src/main.c", 20),
    }
    assert expected <= found, expected - found
    names = {s[0] for s in found}
    # Comments, strings, locals and non-source files are not symbols.
    assert not {"fake", "not_code", "i", "x", "id"} & names


def test_symbol_lookup_outline_and_map():
    idx = _index()
    text = idx.describe_symbol("app_init")
    assert "function  src/main.c:10" in text and "prototype include/app.h:16" in text
    assert "src/main.c:17" in text  # the call site
    assert "Symbols matching" in idx.describe_symbol("app_")
    assert "No symbol named" in idx.describe_symbol("nope")
    assert "    14  function  int app_read(sensor_t *s, uint32_t timeout)" in idx.describe_outline("src/main.c")
    project = idx.project_map()
    assert "2 source file(s)" in project and "functions: helper, app_init, app_read, SysTick_Handler" in project


def test_index_is_cached_by_content():
    files = {"src/main.c": {"content": SOURCE}}
    assert index_for(files) is index_for(dict(files))
    assert index_for({"src/main.c": {"content": SOURCE + "\nint extra(void) { return 1; }\n"}}) is not index_for(files)
