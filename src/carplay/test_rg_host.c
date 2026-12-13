/* nbt_carplay host test: iAP2 RouteGuidanceUpdate (0x5201) TLV parsing (cp_rg.h).
 * SPDX-License-Identifier: GPL-3.0-only
 * Copyright (C) 2026 Valentin Radu
 *
 *   gcc -std=gnu99 -Wall -Wextra -Isrc/carplay src/carplay/test_rg_host.c -o test_rg && ./test_rg
 */
#include <stdio.h>
#include <string.h>
#include "cp_rg.h"

static int g_failed, g_checks;

static void expect_ll(const char* what, long long got, long long want)
{
    ++g_checks;
    if (got != want) {
        printf("FAIL %s: got %lld, expected %lld\n", what, got, want);
        ++g_failed;
    }
}

static void expect_u(const char* what, unsigned got, unsigned want)
{
    ++g_checks;
    if (got != want) {
        printf("FAIL %s: got %u, expected %u\n", what, got, want);
        ++g_failed;
    }
}

static void expect_str(const char* what, const char* got, const char* want)
{
    ++g_checks;
    if (strcmp(got, want) != 0) {
        printf("FAIL %s: got \"%s\", expected \"%s\"\n", what, got, want);
        ++g_failed;
    }
}

static unsigned add_u8(unsigned char* b, unsigned at, unsigned id, unsigned v)
{
    b[at] = 0; b[at + 1] = 5; b[at + 2] = (unsigned char)(id >> 8); b[at + 3] = (unsigned char)id;
    b[at + 4] = (unsigned char)v;
    return at + 5;
}

static unsigned add_u16s(unsigned char* b, unsigned at, unsigned id, unsigned a, unsigned c, int two)
{
    const unsigned len = two ? 8 : 6;
    b[at] = 0; b[at + 1] = (unsigned char)len; b[at + 2] = (unsigned char)(id >> 8); b[at + 3] = (unsigned char)id;
    b[at + 4] = (unsigned char)(a >> 8); b[at + 5] = (unsigned char)a;
    if (two) { b[at + 6] = (unsigned char)(c >> 8); b[at + 7] = (unsigned char)c; }
    return at + len;
}

static unsigned add_u32(unsigned char* b, unsigned at, unsigned id, unsigned v)
{
    b[at] = 0; b[at + 1] = 8; b[at + 2] = (unsigned char)(id >> 8); b[at + 3] = (unsigned char)id;
    b[at + 4] = (unsigned char)(v >> 24); b[at + 5] = (unsigned char)(v >> 16);
    b[at + 6] = (unsigned char)(v >> 8); b[at + 7] = (unsigned char)v;
    return at + 8;
}

static unsigned add_u64(unsigned char* b, unsigned at, unsigned id, unsigned long long v)
{
    int i;
    b[at] = 0; b[at + 1] = 12; b[at + 2] = (unsigned char)(id >> 8); b[at + 3] = (unsigned char)id;
    for (i = 0; i < 8; ++i)
        b[at + 4 + i] = (unsigned char)(v >> ((7 - i) * 8));
    return at + 12;
}

int main(void)
{
    struct cp_rg_state rg;
    unsigned char buf[128];
    char summary[128];
    unsigned at = 0;
    int changed = 0;

    cp_rg_init(&rg);
    expect_ll("init eta_s", rg.eta_s, -1);
    expect_ll("init dist_rem_m", rg.dist_rem_m, -1);

    /* Full 0x5201 update with u32 TimeRemainingToDestination (6) and DistanceRemaining (7) */
    at = add_u8(buf, at, 1, 1);
    at = add_u32(buf, at, 6, 1860);     /* 31 min */
    at = add_u32(buf, at, 7, 24500);    /* 24.5 km */
    at = add_u32(buf, at, 10, 450);     /* 450 m to turn */
    at = add_u8(buf, at, 12, 2);        /* m */
    at = add_u16s(buf, at, 13, 2, 3, 1);
    cp_rg_param_summary(buf, at, summary, sizeof(summary));
    expect_str("param summary", summary, "1(1) 6(4) 7(4) 10(4) 12(1) 13(4)");

    cp_rg_apply_5201(&rg, buf, at, &changed);
    expect_u("state guiding", rg.state, 1);
    expect_u("state changed", (unsigned)changed, 1);
    expect_ll("eta_s 31m", rg.eta_s, 1860);
    expect_ll("dist_rem_m", rg.dist_rem_m, 24500);
    expect_ll("dist_m", rg.dist, 450);
    expect_u("unit m", rg.unit, 1);
    expect_u("cur", rg.cur, 2);
    expect_u("next", rg.next, 3);

    /* Partial distance-only update preserves ETA and remaining distance */
    at = 0;
    at = add_u32(buf, at, 10, 320);
    cp_rg_apply_5201(&rg, buf, at, &changed);
    expect_u("partial no state change", (unsigned)changed, 0);
    expect_ll("partial dist updated", rg.dist, 320);
    expect_ll("partial eta preserved", rg.eta_s, 1860);
    expect_ll("partial dist_rem preserved", rg.dist_rem_m, 24500);

    /* 64-bit TimeRemainingToDestination (if iOS sends u64) */
    at = 0;
    at = add_u64(buf, at, 6, 4200ULL);
    cp_rg_apply_5201(&rg, buf, at, &changed);
    expect_ll("u64 eta_s", rg.eta_s, 4200);

    /* A silly 8 byte value (top bit set: would be negative as long long) is capped, not wrapped (review on #53) */
    at = 0;
    at = add_u64(buf, at, 6, 0xFFFFFFFFFFFFFFF0ULL);
    at = add_u64(buf, at, 7, 0x8000000000000000ULL);
    cp_rg_apply_5201(&rg, buf, at, &changed);
    expect_ll("huge eta_s capped", rg.eta_s, CP_RG_MAX);
    expect_ll("huge dist_rem_m capped", rg.dist_rem_m, CP_RG_MAX);

    /* Stopping guidance clears ETA and remaining distance */
    at = 0;
    at = add_u8(buf, at, 1, 0);
    cp_rg_apply_5201(&rg, buf, at, &changed);
    expect_u("stopped state", rg.state, 0);
    expect_u("stopped state changed", (unsigned)changed, 1);
    expect_ll("eta cleared on stop", rg.eta_s, -1);
    expect_ll("dist_rem cleared on stop", rg.dist_rem_m, -1);

    printf("%d/%d checks passed\n", g_checks - g_failed, g_checks);
    return g_failed ? 1 : 0;
}
