/* Gate-level co-simulation harness for Kairos.
 *
 * Drives the post-synthesis netlist exactly as the demo board would: holds
 * reset, clocks a program in through the real SPI loader (so the loader is
 * exercised, not bypassed), releases CS, then runs and records every pin
 * transition.  The trace format matches the golden model's so the two can be
 * compared directly.
 *
 * Pin numbering, as the ISA sees it:
 *    0..7   ui_in[0..7]    driven by this harness
 *    8..15  uo_out[0..7]   read from the design
 *   16..23  uio[0..7]      driven by the design when uio_oe is set,
 *                          otherwise a pull-up or external stimulus
 *
 * usage: csim <program.hex> <cycles> [pullup_pin ...] [--stim pin:cycle:val ...]
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>

void     sim_reset(void);
void     sim_cycle(void);
void     sim_settle(void);
void     set_input(const char *name, uint32_t val);
uint32_t get_output(const char *name);
void     mem_preload(uint32_t addr, uint32_t val);
int      sim_stats_cells(void);
int      sim_stats_ffs(void);

#define MAXSTIM 256
struct stim { int pin; long cycle; int val; };
static struct stim stims[MAXSTIM];
static int nstim = 0;
static int pullup[24];

static uint32_t prog[512];
static int proglen = 0;

static long  now = 0;
static int   ui_val = 0;          /* what we drive on ui_in */
static int   last_pin[24];        /* -1 = Z */

/* resolve the 24 ISA pins and print any that changed */
static void record(void)
{
    uint32_t uo  = get_output("uo_out");
    uint32_t uio = get_output("uio_out");
    uint32_t oe  = get_output("uio_oe");
    int cur[24], i;

    for (i = 0; i < 8; i++) cur[i] = (ui_val >> i) & 1;
    for (i = 0; i < 8; i++) cur[8 + i] = (uo >> i) & 1;
    for (i = 0; i < 8; i++) {
        int driven = (oe >> i) & 1;
        if (driven)            cur[16 + i] = (uio >> i) & 1;
        else if (pullup[16+i]) cur[16 + i] = 1;
        else                   cur[16 + i] = -1;     /* high-Z */
    }
    /* external stimulus overrides an undriven pin */
    for (i = 0; i < nstim; i++)
        if (stims[i].cycle <= now && stims[i].pin >= 16 &&
            !((oe >> (stims[i].pin - 16)) & 1))
            cur[stims[i].pin] = stims[i].val;
    for (i = 0; i < nstim; i++)
        if (stims[i].cycle <= now && stims[i].pin < 8)
            cur[stims[i].pin] = stims[i].val;

    for (i = 0; i < 24; i++) {
        if (cur[i] != last_pin[i]) {
            if (cur[i] < 0) printf("%ld %d z\n", now, i);
            else            printf("%ld %d %d\n", now, i, cur[i]);
            last_pin[i] = cur[i];
        }
    }
}

/* feed uio_in back from what the design drives, plus pull-ups and stimulus */
static void drive_inputs(void)
{
    uint32_t uio = get_output("uio_out");
    uint32_t oe  = get_output("uio_oe");
    uint32_t in  = 0;
    int i, j;

    for (i = 0; i < 8; i++) {
        int v;
        if ((oe >> i) & 1)        v = (uio >> i) & 1;   /* read back our own */
        else if (pullup[16 + i])  v = 1;
        else                      v = 0;
        for (j = 0; j < nstim; j++)
            if (stims[j].pin == 16 + i && stims[j].cycle <= now &&
                !((oe >> i) & 1))
                v = stims[j].val;
        in |= ((uint32_t)v) << i;
    }
    set_input("uio_in", in);

    /* ui_in: loader pins plus any stimulus on pins 3..7 */
    uint32_t u = ui_val;
    for (j = 0; j < nstim; j++)
        if (stims[j].pin < 8 && stims[j].cycle <= now)
            u = (u & ~(1u << stims[j].pin)) |
                (((uint32_t)stims[j].val) << stims[j].pin);
    ui_val = u;
    set_input("ui_in", u);
}

static void tick(void)
{
    drive_inputs();
    sim_settle();
    record();
    sim_cycle();
    now++;
}

static void set_ld(int sck, int mosi, int cs)
{
    ui_val = (ui_val & ~0x7) | (sck & 1) | ((mosi & 1) << 1) | ((cs & 1) << 2);
}

int main(int argc, char **argv)
{
    if (argc < 3) {
        fprintf(stderr, "usage: csim <prog.hex> <cycles> [pullups...] "
                        "[--stim pin:cycle:val ...]\n");
        return 2;
    }
    long maxcyc = atol(argv[2]);
    int i, mode_stim = 0;
    for (i = 3; i < argc; i++) {
        if (!strcmp(argv[i], "--stim")) { mode_stim = 1; continue; }
        if (mode_stim) {
            int p; long c; int v;
            if (sscanf(argv[i], "%d:%ld:%d", &p, &c, &v) == 3 &&
                nstim < MAXSTIM) {
                stims[nstim].pin = p; stims[nstim].cycle = c;
                stims[nstim].val = v; nstim++;
            }
        } else {
            int p = atoi(argv[i]);
            if (p >= 0 && p < 24) pullup[p] = 1;
        }
    }

    FILE *f = fopen(argv[1], "r");
    if (!f) { fprintf(stderr, "cannot open %s\n", argv[1]); return 2; }
    while (proglen < 512 && fscanf(f, "%x", &prog[proglen]) == 1) proglen++;
    fclose(f);
    fprintf(stderr, "csim: %d cells, %d flip-flops, %d instruction words\n",
            sim_stats_cells(), sim_stats_ffs(), proglen);

    for (i = 0; i < 24; i++) last_pin[i] = -2;   /* force a first print */
    sim_reset();

    /* ---- reset, with the loader idle (CS high) */
    set_ld(0, 0, 1);
    set_input("ena", 1);
    set_input("rst_n", 0);
    for (i = 0; i < 8; i++) tick();
    set_input("rst_n", 1);
    for (i = 0; i < 4; i++) tick();

    /* ---- load the program through the real SPI loader, MSB first */
    set_ld(0, 0, 0);                      /* CS low */
    for (i = 0; i < 4; i++) tick();
    for (i = 0; i < proglen; i++) {
        int b;
        for (b = 31; b >= 0; b--) {
            int bit = (prog[i] >> b) & 1;
            set_ld(0, bit, 0);
            tick(); tick();
            set_ld(1, bit, 0);            /* rising edge here */
            tick(); tick();
        }
    }
    set_ld(0, 0, 0);
    for (i = 0; i < 4; i++) tick();
    set_ld(0, 0, 1);                      /* CS high -> run */
    fprintf(stderr, "csim: load done at cycle %ld\n", now);
    printf("# run starts %ld\n", now);
    long run_start = now;

    while (now - run_start < maxcyc) tick();
    fprintf(stderr, "csim: finished at cycle %ld\n", now);
    return 0;
}
