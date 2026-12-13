// Host test of hud_6wa.hpp: 6WA HUD top line (21 cols: ETA in minutes, song title, caller name, street, idle media).
//   g++ -std=gnu++0x -Wall -Wextra -Isrc/android_auto/knob src/android_auto/knob/test_hud_6wa_host.cpp -o /tmp/thud && /tmp/thud
#include "hud_6wa.hpp"
#include <stdio.h>

static int g_fail = 0, g_n = 0;

static std::string isoMsg(const std::string& ascii) {
    std::string o(1, '\x01');
    o += ascii;
    o += '\0';
    return o;
}

static void check(const char* what, const std::string& got, const std::string& want) {
    ++g_n;
    if (got == want) return;
    ++g_fail;
    printf("FAIL %s:\n  got  '%s' (len %u)\n  want '%s' (len %u)\n", what,
           got.size() > 1 ? got.c_str() + 1 : "", (unsigned)got.size(),
           want.size() > 1 ? want.c_str() + 1 : "", (unsigned)want.size());
}

static void checkEq(const char* what, const std::string& got, const std::string& want) {
    ++g_n;
    if (got == want) return;
    ++g_fail;
    printf("FAIL %s: got '%s', want '%s'\n", what, got.c_str(), want.c_str());
}

static void checkInt(const char* what, int got, int want) {
    ++g_n;
    if (got == want) return;
    ++g_fail;
    printf("FAIL %s: got %d, want %d\n", what, got, want);
}

int main() {
    // 1. ETA formatting
    checkEq("eta neg", hud6wa::formatEtaCompact(-1), "");
    checkEq("eta 10s", hud6wa::formatEtaCompact(10), "1 min");
    checkEq("eta 0s", hud6wa::formatEtaCompact(0), "0 min");
    checkEq("eta 31m", hud6wa::formatEtaCompact(31 * 60), "31 min");
    checkEq("eta 31m29s rounds down", hud6wa::formatEtaCompact(31 * 60 + 29), "31 min");
    checkEq("eta 31m30s rounds up", hud6wa::formatEtaCompact(31 * 60 + 30), "32 min");
    checkEq("eta 1h05", hud6wa::formatEtaCompact(65 * 60), "1h05");
    checkEq("eta tight", hud6wa::formatEtaCompact(14 * 60, true), "14min");
    // review on #53: the phone's 8 byte value must not overflow the minutes, negatives dropped
    checkEq("eta huge clamps to 99h59", hud6wa::formatEtaCompact(0x7FFFFFFFFFFFFFFFLL), "99h59");
    checkEq("eta just over the cap", hud6wa::formatEtaCompact(100LL * 3600), "99h59");
    checkEq("eta negative dropped", hud6wa::formatEtaCompact(-12345), "");
    checkEq("eta verbose huge", hud6wa::formatEtaVerbose(0x7FFFFFFFFFFFFFFFLL), "ETA 99h 59m");
    checkEq("eta verbose", hud6wa::formatEtaVerbose(14 * 60), "ETA 14 min");
    checkEq("eta verbose hours", hud6wa::formatEtaVerbose(75 * 60), "ETA 1h 15m");

    // 2. RAM file parsing (media & calls)
    checkInt("media playing", hud6wa::parseMediaState("2\n"), 2);
    checkInt("media paused", hud6wa::parseMediaState("3\r\n"), 3);
    checkInt("media empty", hud6wa::parseMediaState(""), 0);

    hud6wa::HudMedia m;
    hud6wa::parseNowPlaying("Blinding Lights\nThe Weeknd\n0 12\n", 2, m);
    checkInt("np playing", m.playing ? 1 : 0, 1);
    checkEq("np title", m.title, "Blinding Lights");
    checkEq("np artist", m.artist, "The Weeknd");

    hud6wa::HudMedia paused;
    hud6wa::parseNowPlaying("Blinding Lights\nThe Weeknd\n0 12\n", 3, paused);
    checkInt("np paused", paused.playing ? 1 : 0, 0);

    hud6wa::HudCall callActive, callNumOnly, callEnded;
    hud6wa::parseCallFile("4 1\n5551234\nMom\n", callActive);
    checkInt("call active", callActive.active ? 1 : 0, 1);
    checkEq("call name", callActive.name, "Mom");
    hud6wa::parseCallFile("2 1\n5551234\n\n", callNumOnly);
    checkInt("call num-only active", callNumOnly.active ? 1 : 0, 1);
    checkEq("call number", callNumOnly.number, "5551234");
    hud6wa::parseCallFile("0 1\n5551234\nMom\n", callEnded);
    checkInt("call disconnected inactive", callEnded.active ? 1 : 0, 0);

    // 3. Cruising during nav (> 300 m): ETA | Song within 21 cols
    check("cruise eta|song fits 21",
          hud6wa::formatHudTopLine(true, 1200, "Woodward Ave", 14 * 60, m),
          isoMsg("14min | Blinding"));

    // Long song trimmed cleanly on word boundary within 21 cols
    hud6wa::HudMedia longSong;
    longSong.playing = true;
    longSong.title = "Bohemian Rhapsody Remastered";
    check("cruise eta|long song word trim",
          hud6wa::formatHudTopLine(true, 1200, "Woodward Ave", 14 * 60, longSong),
          isoMsg("14min | Bohemian"));

    // Active call replaces song in top bar
    check("cruise eta|call name overrides song",
          hud6wa::formatHudTopLine(true, 1200, "Woodward Ave", 14 * 60, m, callActive),
          isoMsg("14 min | Mom"));
    check("cruise eta|call number when no name",
          hud6wa::formatHudTopLine(true, 1200, "Woodward Ave", 14 * 60, m, callNumOnly),
          isoMsg("14 min | 5551234"));

    // 4. Approaching turn (<= 300 m): ETA | street if both fit, else street up to 21 cols
    check("near turn eta|short street fits",
          hud6wa::formatHudTopLine(true, 250, "Woodward Ave", 14 * 60, m),
          isoMsg("14 min | Woodward Ave"));
    check("near turn long street drops eta prefix",
          hud6wa::formatHudTopLine(true, 250, "Northwestern Hwy", 14 * 60, m),
          isoMsg("Northwestern Hwy"));
    check("near turn >21 street truncates to 21",
          hud6wa::formatHudTopLine(true, 250, "Northwestern Highway West", 14 * 60, m),
          isoMsg("Northwestern Highway"));

    // 5. Paused / no song fallbacks during nav
    check("paused with street + eta",
          hud6wa::formatHudTopLine(true, 1200, "Woodward Ave", 14 * 60, paused),
          isoMsg("14 min | Woodward Ave"));
    // the text gets what the ETA leaves: a long single word is cut hard, never dropped ("14min |" alone)
    hud6wa::HudMedia oneWord;
    oneWord.playing = true; oneWord.title = "Supercalifragilisticexpialidocious";
    check("cruise eta|one long word is cut, not dropped",
          hud6wa::formatHudTopLine(true, 1200, "Woodward Ave", 14 * 60, oneWord),
          isoMsg("14min | Supercalifrag"));
    check("paused eta|long one-word street, abbreviated then cut",
          hud6wa::formatHudTopLine(true, 1200, "Hauptbahnhofstra\xC3\x9F" "e", 14 * 60, paused),
          isoMsg("14min | Hauptbahnhofs"));
    check("paused eta|long street cut on a word",
          hud6wa::formatHudTopLine(true, 1200, "Northwestern Highway", 14 * 60, paused),
          isoMsg("14min | Northwestern"));
    check("paused eta in hours|street",
          hud6wa::formatHudTopLine(true, 1200, "Woodward Ave", 65 * 60, paused),
          isoMsg("1h05 | Woodward Ave"));
    check("paused no street + eta",
          hud6wa::formatHudTopLine(true, 1200, "", 14 * 60, paused),
          isoMsg("ETA 14 min"));
    check("no eta + song while cruising",
          hud6wa::formatHudTopLine(true, 1200, "Woodward Ave", -1, m),
          isoMsg("Blinding Lights"));
    check("no eta + paused -> street up to 21 cols",
          hud6wa::formatHudTopLine(true, 1200, "Northwestern Highway", -1, paused),
          isoMsg("Northwestern Highway"));

    // 6. Idle media / call mode (not navigating)
    hud6wa::HudMedia shortSong;
    shortSong.playing = true; shortSong.title = "Dreams"; shortSong.artist = "Fleetwood";
    check("idle short song|artist",
          hud6wa::formatHudTopLine(false, -1, "", -1, shortSong),
          isoMsg("Dreams | Fleetwood"));
    check("idle song too long for artist",
          hud6wa::formatHudTopLine(false, -1, "", -1, m),
          isoMsg("Blinding Lights"));
    check("idle call overrides song",
          hud6wa::formatHudTopLine(false, -1, "", -1, m, callActive),
          isoMsg("Call: Mom"));
    check("idle paused clears",
          hud6wa::formatHudTopLine(false, -1, "", -1, paused),
          isoMsg(""));

    // 7. Non-Latin-1 UTF-16BE still triggers cleanly on 21-col song/street
    hud6wa::HudMedia uni;
    uni.playing = true; uni.title = "\xC5\xBD" "velg\xC4\x97";   // Žvelgė
    std::string codedUni = hud6wa::formatHudTopLine(false, -1, "", -1, uni);
    checkInt("utf16 coded header byte", codedUni.empty() ? -1 : (unsigned char)codedUni[0], 0);

    printf("%d/%d checks passed\n", g_n - g_fail, g_n);
    return g_fail ? 1 : 0;
}
