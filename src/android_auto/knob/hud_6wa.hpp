// hud_6wa.hpp - 6WA HUD top-line formatting (ETA in minutes, Now Playing song, street) and RAM file parsing.
//
// F10 2013 (6WA + factory HUD, car 2026-12-13): MOST 0101 82/00 slot 0x0C holds 21 display columns, 0x10 holds 4
// (distance), 0x0D holds 4 (unit). Neither CarPlay (iAP2 0x5201) nor this car (no KAFAS/SLI) provides a speed limit.
#pragma once
#include "cluster_text.hpp"
#include <stdio.h>
#include <stdlib.h>
#include <string>
#include <vector>

namespace hud6wa {

const int kHudTopCols = 21;
const int kTurnNearM = 300;

struct HudMedia {
    bool playing;
    std::string title;
    std::string artist;
    HudMedia() : playing(false) {}
};

struct HudCall {
    bool active;
    std::string name;
    std::string number;
    HudCall() : active(false) {}
};

inline std::string trim(const std::string& s) {
    size_t a = 0, b = s.size();
    while (a < b && (s[a] == ' ' || s[a] == '\t' || s[a] == '\r' || s[a] == '\n')) ++a;
    while (b > a && (s[b - 1] == ' ' || s[b - 1] == '\t' || s[b - 1] == '\r' || s[b - 1] == '\n')) --b;
    return s.substr(a, b - a);
}

// /fs/ram3/nbt-aa-media: "2\n" playing, "3\n" paused, 0 unknown
inline int parseMediaState(const std::string& content) {
    const std::string t = trim(content);
    if (t.empty()) return 0;
    const int v = atoi(t.c_str());
    return (v == 2 || v == 3) ? v : 0;
}

// /fs/ram3/nbt-cp-nowplaying (or nbt-aa-nowplaying): line 1 = title, line 2 = artist
inline void parseNowPlaying(const std::string& content, int mediaState, HudMedia& out) {
    out = HudMedia();
    const size_t nl1 = content.find('\n');
    out.title = trim(nl1 == std::string::npos ? content : content.substr(0, nl1));
    if (nl1 != std::string::npos) {
        const size_t nl2 = content.find('\n', nl1 + 1);
        out.artist = trim(nl2 == std::string::npos ? content.substr(nl1 + 1) : content.substr(nl1 + 1, nl2 - nl1 - 1));
    }
    // Treat non-empty title as playing unless explicitly paused (3)
    out.playing = !out.title.empty() && (mediaState == 2 || mediaState == 0);
}

// /fs/ram3/nbt-cp-call: line 1 = "status direction" (1..5 = sending/ringing/connecting/active/held), line 2 = number, line 3 = name
inline void parseCallFile(const std::string& content, HudCall& out) {
    out = HudCall();
    if (trim(content).empty()) return;
    const size_t nl1 = content.find('\n');
    const std::string line1 = trim(nl1 == std::string::npos ? content : content.substr(0, nl1));
    const int st = atoi(line1.c_str());
    if (st < 1 || st > 5) return;
    if (nl1 != std::string::npos) {
        const size_t nl2 = content.find('\n', nl1 + 1);
        out.number = trim(nl2 == std::string::npos ? content.substr(nl1 + 1) : content.substr(nl1 + 1, nl2 - nl1 - 1));
        if (nl2 != std::string::npos) {
            const size_t nl3 = content.find('\n', nl2 + 1);
            out.name = trim(nl3 == std::string::npos ? content.substr(nl2 + 1) : content.substr(nl2 + 1, nl3 - nl2 - 1));
        }
    }
    out.active = !out.name.empty() || !out.number.empty();
}

// the ETA as minutes, from a value that came as up to 8 bytes from the phone: negative or unknown -> -1, anything
// above 99 h 59 min shows as that (review on #53: a silly value must not overflow the minutes maths)
const long long kEtaMaxSec = 99LL * 3600 + 59 * 60;
inline long long etaMinutes(long long etaSec) {
    if (etaSec < 0) return -1;
    if (etaSec > kEtaMaxSec) etaSec = kEtaMaxSec;
    long long mins = (etaSec + 30) / 60;
    if (etaSec > 0 && mins == 0) mins = 1;
    return mins;
}

// "14 min" ("14min" when tight: never "14m", which next to a distance reads like 14 metres), "1h05" from an hour on
inline std::string formatEtaCompact(long long etaSec, bool tight = false) {
    const long long mins = etaMinutes(etaSec);
    if (mins < 0) return "";
    char buf[24];
    if (mins < 60) snprintf(buf, sizeof(buf), tight ? "%lldmin" : "%lld min", mins);
    else snprintf(buf, sizeof(buf), "%lldh%02lld", mins / 60, mins % 60);
    return buf;
}

inline std::string formatEtaVerbose(long long etaSec) {
    const long long mins = etaMinutes(etaSec);
    if (mins < 0) return "";
    char buf[32];
    if (mins < 60) snprintf(buf, sizeof(buf), "ETA %lld min", mins);
    else snprintf(buf, sizeof(buf), "ETA %lldh %02lldm", mins / 60, mins % 60);
    return buf;
}

inline int displayCols(const std::string& utf8) {
    const std::vector<unsigned> cp = ctext::codePoints(utf8);
    return ctext::width(cp, cp.size());
}

// "14 min | rest": rest gets the columns the ETA leaves ("14min" when "14 min" leaves too few for all of it), cut on a
// word when that keeps 6 columns, else hard. Fitting the whole line instead cut a long single word away and left
// "14min |" alone.
inline std::string etaLine(const std::string& eta, const std::string& etaTight, const std::vector<unsigned>& rest) {
    std::string pre = eta + " | ";
    if ((int)pre.size() + ctext::width(rest, rest.size()) > kHudTopCols) pre = etaTight + " | ";
    const int cols = kHudTopCols - (int)pre.size();
    const std::vector<unsigned> fitted = ctext::fitWidth(rest, cols, cols);
    std::vector<unsigned> line(pre.begin(), pre.end());   // digits, "h", "min", " | ": ASCII
    line.insert(line.end(), fitted.begin(), fitted.end());
    return ctext::coded(line);
}

// Build the MOST-coded string ([01][Latin-1][00] or [00][UTF-16BE][00 00]) for HUD slot 0x0C (21 cols).
// Priority: active call name replaces song title (e.g. "14 min | CallName" instead of "14 min | Song").
inline std::string formatHudTopLine(bool navigating, long long distM, const std::string& road, long long etaSec,
                                      const HudMedia& media, const HudCall& call = HudCall()) {
    const std::string caller = call.active ? trim(!call.name.empty() ? call.name : call.number) : "";
    const std::string song = media.playing ? trim(media.title) : "";
    const std::string detail = !caller.empty() ? caller : song;
    const std::string artist = (caller.empty() && media.playing) ? trim(media.artist) : "";
    const std::string roadTrim = trim(road);

    if (!navigating) {
        if (detail.empty()) return ctext::text("", kHudTopCols);
        if (!caller.empty()) {
            const std::string labeled = "Call: " + caller;
            return ctext::text(displayCols(labeled) <= kHudTopCols ? labeled : caller, kHudTopCols);
        }
        if (!artist.empty()) {
            const std::string both = song + " | " + artist;
            if (displayCols(both) <= kHudTopCols) return ctext::text(both, kHudTopCols);
        }
        return ctext::text(song, kHudTopCols);
    }

    const std::string etaShort = formatEtaCompact(etaSec), etaTight = formatEtaCompact(etaSec, true);
    const bool turnNear = (distM >= 0 && distM <= kTurnNearM && !roadTrim.empty());
    if (turnNear) {
        if (!etaShort.empty()) {
            const std::string combined = etaShort + " | " + roadTrim, tight = etaTight + " | " + roadTrim;
            if (displayCols(combined) <= kHudTopCols) return ctext::text(combined, kHudTopCols);
            if (displayCols(tight) <= kHudTopCols) return ctext::text(tight, kHudTopCols);
        }
        return ctext::street(roadTrim, kHudTopCols);
    }

    if (!etaShort.empty() && !detail.empty()) return etaLine(etaShort, etaTight, ctext::codePoints(detail));
    if (!etaShort.empty() && !roadTrim.empty()) {
        std::string cleanRoad = roadTrim;
        if (cleanRoad.compare(0, 9, "Richtung ") == 0) cleanRoad.erase(0, 9);
        return etaLine(etaShort, etaTight, ctext::fitStreet(ctext::codePoints(cleanRoad), kHudTopCols));   // "...str."
    }
    if (!etaShort.empty()) return ctext::text(formatEtaVerbose(etaSec), kHudTopCols);
    if (!detail.empty()) return ctext::text(detail, kHudTopCols);
    return ctext::street(roadTrim, kHudTopCols);
}

}  // namespace hud6wa
