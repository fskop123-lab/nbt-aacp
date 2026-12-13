/* nbt_carplay: pure iAP2 RouteGuidanceUpdate (0x5201) TLV helpers.
 * SPDX-License-Identifier: GPL-3.0-only
 * Copyright (C) 2026 Valentin Radu
 */
#ifndef NBT_CARPLAY_CP_RG_H
#define NBT_CARPLAY_CP_RG_H

#include <stdio.h>

static inline unsigned cp_rg_u16(const unsigned char* p)
{
    return ((unsigned)p[0] << 8) | p[1];
}

/* a time or distance from the phone (up to 8 bytes) as a non-negative number, capped well below any overflow:
 * 0..CP_RG_MAX (about 11.6 days in seconds, 1000000 km in metres) */
#define CP_RG_MAX 1000000000LL
static inline long long cp_rg_capped(unsigned long long v)
{
    return v > (unsigned long long)CP_RG_MAX ? CP_RG_MAX : (long long)v;
}

static inline unsigned long long cp_rg_u64(const unsigned char* p, unsigned len)
{
    unsigned long long r = 0;
    unsigned i;
    for (i = 0; i < len && i < 8; ++i)
        r = (r << 8) | p[i];
    return r;
}

/* Format "id(len) ..." for a 0x5201 message so car logs confirm which TLVs iOS sent. */
static inline void cp_rg_param_summary(const unsigned char* p, unsigned n, char* out, unsigned out_size)
{
    unsigned at = 0, used = 0;
    if (!out || !out_size)
        return;
    out[0] = 0;
    while (at + 4 <= n) {
        const unsigned pl = cp_rg_u16(p + at);
        const unsigned id = cp_rg_u16(p + at + 2);
        int w;
        if (pl < 4 || at + pl > n)
            break;
        w = snprintf(out + used, out_size - used, "%s%u(%u)", used ? " " : "", id, pl - 4);
        if (w <= 0 || (unsigned)w >= out_size - used)
            break;
        used += (unsigned)w;
        at += pl;
    }
}

/* Update persistent route-guidance fields from one iAP2 0x5201 message.
 * Preserves fields omitted from partial updates; resets ETA / remaining distance when guidance stops. */
struct cp_rg_state {
    unsigned state, unit, cur, next, has_next, lane, lanes_on;
    long long dist, eta_s, dist_rem_m;
};

static inline void cp_rg_init(struct cp_rg_state* rg)
{
    rg->state = rg->unit = rg->cur = rg->next = rg->has_next = rg->lane = rg->lanes_on = 0;
    rg->dist = -1;
    rg->eta_s = -1;
    rg->dist_rem_m = -1;
}

static inline void cp_rg_apply_5201(struct cp_rg_state* rg, const unsigned char* p, unsigned n, int* state_changed)
{
    static const unsigned char units[5] = {3, 5, 1, 7, 6};   /* km, mi, m, yd, ft -> nav.state */
    unsigned at = 0;
    if (state_changed)
        *state_changed = 0;
    while (at + 4 <= n) {
        const unsigned pl = cp_rg_u16(p + at);
        const unsigned id = cp_rg_u16(p + at + 2);
        const unsigned char* v = p + at + 4;
        const unsigned l = pl - 4;
        if (pl < 4 || at + pl > n)
            break;
        switch (id) {
        case 1:   /* RouteGuidanceState: 1 = guiding, 6 = proceed to route */
            if (l >= 1) {
                if (v[0] != rg->state && state_changed)
                    *state_changed = 1;
                rg->state = v[0];
                if (rg->state != 1 && rg->state != 6) {
                    rg->eta_s = -1;
                    rg->dist_rem_m = -1;
                }
            }
            break;
        case 6:   /* TimeRemainingToDestination (seconds) */
            if (l >= 1 && l <= 8)
                rg->eta_s = cp_rg_capped(cp_rg_u64(v, l));
            break;
        case 7:   /* DistanceRemaining (metres) */
            if (l >= 1 && l <= 8)
                rg->dist_rem_m = cp_rg_capped(cp_rg_u64(v, l));
            break;
        case 10:  /* DistanceToNextManeuver (metres) */
            if (l >= 1 && l <= 8)
                rg->dist = cp_rg_capped(cp_rg_u64(v, l));
            break;
        case 12:  /* DistanceDisplayUnits */
            if (l >= 1)
                rg->unit = v[0] < 5 ? units[v[0]] : 0;
            break;
        case 13:  /* ManeuverState indices */
            if (l >= 2) {
                rg->cur = cp_rg_u16(v);
                rg->has_next = l >= 4;
                if (rg->has_next)
                    rg->next = cp_rg_u16(v + 2);
            }
            break;
        case 16:  /* LaneGuidanceCurrentIndex */
            if (l >= 2)
                rg->lane = cp_rg_u16(v);
            break;
        case 18:  /* LaneGuidanceShowing */
            if (l >= 1)
                rg->lanes_on = v[0];
            break;
        default:
            break;
        }
        at += pl;
    }
}

#endif
