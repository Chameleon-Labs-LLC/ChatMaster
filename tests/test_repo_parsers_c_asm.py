"""C, C++ and assembly symbol extraction (ops issue 152).

A DOS-era C repository indexed 13 symbols, all from its one .js file: C
files were classified as code but had no extractor, and .mjs and .asm
files were not indexed at all.
"""
import time
from pathlib import Path

from app.repo_knowledge import RepositoryKnowledge
from app.repo_parsers import (
    extract_asm_symbols,
    extract_c_symbols,
    extract_js_symbols,
    extract_symbols,
)

C_SOURCE = r'''
#include <dos.h>
#ifndef CARD_H
#define CARD_H
#endif
#define OPL_PORT 0x388
#define VERSION "1.2" /* text */
#define MAGIC 'M'
#define DSP_RESET(base) ((base) + 0x6)
#define LONG_ONE(a, b) \
    do { foo(a); } while (0)

static unsigned long table[256];
static const char *names[] = { "one {", "two }" };
static int (*handler)(int);

typedef struct {
    unsigned port;
    unsigned irq;
} blaster_t;

struct voice {
    int note;
};

enum mode { MODE_A, MODE_B };

typedef unsigned char byte;
typedef void (*callback_t)(int);

/* Waits for a byte from the DSP.
 * Returns it, or -1. */
static int dsp_read(unsigned base)
{
    char *s = "not { a brace";  /* nor } this */
    if (base) {
        for (;;) { break; }
    }
    return '{';
}

// Old-style handler.
void interrupt far timer_isr(void)
{
    asm { cli }
}

unsigned long __cdecl crc32_far(const unsigned char __far *data,
                                unsigned len)
{
    return 0;
}

int old_style(a, b)
int a;
char *b;
{
    return a;
}

main()
{
    return 0;
}

int forward(int x);
'''


def _by_name(symbols):
    return {s["name"]: s for s in symbols}


def test_c_functions_including_dos_dialects():
    symbols = _by_name(extract_c_symbols(C_SOURCE, "card.c", "c"))
    for name in ("dsp_read", "timer_isr", "crc32_far", "old_style", "main"):
        assert symbols[name]["type"] == "function", name
    assert symbols["dsp_read"]["signature"] == "static int dsp_read(unsigned base)"
    assert symbols["dsp_read"]["docstring"].startswith("Waits for a byte")
    assert symbols["dsp_read"]["line_end"] > symbols["dsp_read"]["line_start"]
    assert symbols["timer_isr"]["docstring"] == "Old-style handler."
    assert "const unsigned char __far *data, unsigned len" in symbols["crc32_far"]["signature"]
    assert symbols["old_style"]["signature"].startswith("int old_style(a, b)")


def test_c_types_and_macros():
    symbols = _by_name(extract_c_symbols(C_SOURCE, "card.c", "c"))
    for name in ("blaster_t", "voice", "mode", "byte", "callback_t"):
        assert symbols[name]["type"] == "class", name
    assert symbols["OPL_PORT"]["type"] == "macro"
    assert symbols["OPL_PORT"]["signature"] == "OPL_PORT 0x388"
    assert symbols["VERSION"]["signature"] == 'VERSION "1.2"'
    assert symbols["MAGIC"]["signature"] == "MAGIC 'M'"
    assert symbols["DSP_RESET"]["signature"] == "DSP_RESET(base) ((base) + 0x6)"
    assert symbols["LONG_ONE"]["line_end"] == symbols["LONG_ONE"]["line_start"] + 1


def test_c_leaves_out_what_is_not_a_symbol():
    names = set(_by_name(extract_c_symbols(C_SOURCE, "card.c", "c")))
    # Include guard, variables, function pointer, control flow, and a
    # prototype in a .c file (its definition is what counts there).
    assert not names & {
        "CARD_H", "table", "names", "handler", "if", "for", "asm", "forward",
    }


def test_c_header_records_prototypes():
    header = '''
/* Parses BLASTER. */
const char *blaster_parse(const char *text, blaster_t *out);
extern void (*hook)(int);
extern int counter;
DECLARE_THING(foo);
struct ops {
    int (*open)(void);
};
static inline int twice(int x) { return x * 2; }
'''
    symbols = _by_name(extract_c_symbols(header, "src/CARD.H", "c"))
    assert symbols["blaster_parse"]["type"] == "function"
    assert symbols["blaster_parse"]["docstring"] == "Parses BLASTER."
    assert symbols["twice"]["type"] == "function"
    assert symbols["ops"]["type"] == "class"
    assert not set(symbols) & {"hook", "counter", "DECLARE_THING", "open", "void", "int"}


def test_cpp_classes_methods_and_namespaces():
    source = '''
extern "C" {
int c_entry(void);
}
namespace synth {
class Voice : public Base {
public:
    Voice(int n);
    void play(int note) const { on = true; }
    virtual void tune() = 0;
    void del() = delete;
private:
    bool on;
    int volume = 0;
    static const int rate(48000);
};
void Voice::stop() {
}
}
'''
    symbols = {s["qualified_name"]: s for s in extract_c_symbols(source, "voice.hpp", "cpp")}
    assert symbols["Voice"]["type"] == "class"
    assert symbols["Voice::play"]["type"] == "method"
    assert symbols["Voice::play"]["name"] == "play"
    assert symbols["Voice::Voice"]["type"] == "method"
    assert symbols["Voice::stop"]["type"] == "method"
    assert symbols["c_entry"]["type"] == "function"
    assert symbols["Voice::tune"]["type"] == "method"
    assert "Voice::del" in symbols
    assert not {"Voice::volume", "Voice::rate"} & set(symbols)


def test_c_alternative_preprocessor_branches_do_not_hide_later_code():
    source = '''
#ifdef WATCOM
int f(void) {
#define IN_FIRST 1
#else
int g(void) {
#define IN_ELSE 2
#endif
    return 0;
}

int after(void) { return 1; }
'''
    symbols = _by_name(extract_c_symbols(source, "a.c"))
    assert {"f", "after", "IN_FIRST", "IN_ELSE"} <= set(symbols)
    assert "g" not in symbols
    assert symbols["f"]["line_end"] == 10


def test_c_long_statements_stay_fast():
    source = "int " + "a ( b ) " * 40000 + ";\n" + "x " * 200000 + "{ }\nint tail(void) { return 0; }\n"
    start = time.perf_counter()
    symbols = extract_c_symbols(source, "big.h")
    assert time.perf_counter() - start < 5
    assert "tail" in _by_name(symbols)


def test_c_survives_unbalanced_and_empty_input():
    assert extract_c_symbols("", "a.c") == []
    assert extract_c_symbols("int f(void) { if (x) {", "a.c")[0]["name"] == "f"
    assert extract_c_symbols("} } ) int g(void) { }", "a.c")[0]["name"] == "g"
    assert extract_c_symbols("/* never closed\nint f(void) {}", "a.c") is not None


def test_c_extraction_is_linear():
    body = "".join(
        f"/* doc {i} */\nstatic int fn_{i}(int a, char *b)\n{{\n    if (a) {{ return {i}; }}\n    return 0;\n}}\n\n"
        for i in range(4000)
    )
    start = time.perf_counter()
    symbols = extract_c_symbols(body, "big.c")
    assert len(symbols) == 4000
    assert time.perf_counter() - start < 5


ASM_SOURCE = '''
; Timer tick rate.
PIT_RATE    EQU 1193182
%define OPL_BASE 388h
count = 0

SETVEC MACRO num, handler
    mov ax, num
start_inside_macro:
INNER MACRO
ENDM
after_inner_macro:
ENDM

; Writes one OPL register.
opl_write PROC NEAR
    push ax
@@:
.loop:
inner_label:
    mov es:[di], al
    ret
opl_write ENDP

global_entry:
    call opl_write
.local:
    es: mov ax, bx
    ret

voice_t STRUC
    note db ?
voice_t ENDS
'''


def test_asm_symbols():
    symbols = extract_asm_symbols(ASM_SOURCE, "opl.asm")
    by_name = _by_name(symbols)
    assert by_name["opl_write"]["type"] == "function"
    assert by_name["opl_write"]["docstring"] == "Writes one OPL register."
    assert by_name["opl_write"]["line_end"] > by_name["opl_write"]["line_start"]
    assert by_name["global_entry"]["type"] == "function"
    assert by_name["SETVEC"]["type"] == "macro"
    assert by_name["PIT_RATE"]["type"] == "macro"
    assert by_name["PIT_RATE"]["docstring"] == "Timer tick rate."
    assert by_name["OPL_BASE"]["type"] == "macro"
    assert by_name["count"]["type"] == "macro"
    assert by_name["voice_t"]["type"] == "class"
    # Labels inside a PROC or a macro, local labels and segment prefixes.
    assert not set(by_name) & {
        "inner_label", "start_inside_macro", "after_inner_macro", "INNER",
        "loop", "local", ".loop", ".local", "@@", "es",
    }


def test_js_control_flow_is_not_a_method():
    source = '''
export function real(a) {
  if (a) {
  }
  for (const x of a) {
  }
  while (a) {
  }
  switch (a) {
  }
}
class K {
  method(a) {
  }
  delete(id) {
  }
}
'''
    names = [s["name"] for s in extract_js_symbols(source, "x.mjs")]
    assert {"real", "method", "K", "delete"} <= set(names)
    assert not set(names) & {"if", "for", "while", "switch"}


def test_dispatch_and_file_classification():
    assert extract_symbols("int f(void) { return 0; }", "c", "a.c")[0]["name"] == "f"
    assert extract_symbols("f PROC\nf ENDP", "assembly", "a.asm")[0]["name"] == "f"
    classify = RepositoryKnowledge._classify_file
    expected = {
        "a.c": "c", "A.H": "c", "a.cc": "cpp", "a.hxx": "cpp",
        "api.h++": "cpp", "widget.inl": "cpp",
        "a.mjs": "javascript", "a.cjs": "javascript", "a.mts": "typescript",
        "DRIVER.ASM": "assembly", "macros.inc": "assembly", "boot.S": "assembly",
    }
    for name, language in expected.items():
        assert classify(None, Path(name)) == ("code", language), name
