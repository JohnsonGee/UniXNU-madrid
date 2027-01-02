// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "board/Board.h"
#include "board/BoardData.inc"

static const struct MdrScreen screens[] = MDR_SCREENS;
static const struct MdrPanel panels[] = MDR_PANELS;
static const struct MdrChip chips[] = MDR_BUS_CHIPS;
_Static_assert(sizeof(screens) / sizeof(*screens) == MDR_REAR_SCREEN, "screens");
_Static_assert(sizeof(panels) / sizeof(*panels) == MDR_REAR_SCREEN, "panels");
_Static_assert(sizeof(chips) / sizeof(*chips) == MDR_CHIPS, "chips");

const struct MdrScreen *mdr_screen(unsigned connector)
{
    return connector - 1 < MDR_REAR_SCREEN ? &screens[connector - 1] : NULL;
}

const struct MdrPanel *mdr_panel(unsigned connector)
{
    return connector - 1 < MDR_REAR_SCREEN ? &panels[connector - 1] : NULL;
}

const struct MdrChip *mdr_chip(unsigned index) { return index < MDR_CHIPS ? &chips[index] : NULL; }

bool mdr_board_matches(const void *compatible, size_t bytes)
{
    static const char name[] = "xiaomi,madrid";
    const char *text = compatible;
    if (!text || !bytes || text[bytes - 1]) return false;
    // The property is a list of strings.
    for (size_t at = 0; at < bytes;) {
        size_t i = 0;
        while (i < sizeof(name) && text[at + i] == name[i]) {
            if (!name[i++]) return true;
        }
        while (text[at++]) {}
    }
    return false;
}
