/*
 * Sitronix ST7701S 480x640 (BOE IPS) LCM driver
 *
 * Panel identity recovered from Listenner K5 lk.img:
 *   LCM name string : "st7701s_wvga_boeips24"
 *   vendor tag      : "xiel--st7701s_wvga_boeips24"
 *
 * The command table below is a byte-for-byte transcription of the vendor
 * table at lk.img offset 0x36a34 - 0x374c0.  Layout in the binary is a
 * packed array of { u8 cmd; u8 len; u8 data[64]; } (66 bytes per record).
 *
 * Two vendor-specific markers were translated on the way in:
 *   vendor 0xAB, count = N   ->  { REGFLAG_DELAY, N }        (N milliseconds)
 *   vendor 0xAA              ->  { REGFLAG_END_OF_TABLE }
 * Evidence: 0xAB records carry N = 100 / 120 / 10 / 20 at exactly the points
 * where a panel needs a settle delay, and 0xAA closes the table.
 *
 * Only the DSI timing block (lanes / porches / PLL clock) is not present in
 * the LK binary; it is derived from the resolution and marked VERIFY.
 *
 * Copyright (C) 2026
 * GPLv2
 */

#ifndef BUILD_LK
#include <linux/string.h>
#include <linux/kernel.h>
#endif
#include "lcm_drv.h"

/* --------------------------------------------------------------------------- */
/* Local Constants                                                             */
/* --------------------------------------------------------------------------- */

#define FRAME_WIDTH   (480)
#define FRAME_HEIGHT  (640)
#define LCM_DENSITY   (240)

/* physical size in um: ~3.36 inch diagonal at 240 dpi */
#define LCM_PHYSICAL_WIDTH   (50800)
#define LCM_PHYSICAL_HEIGHT  (67700)

/* --------------------------------------------------------------------------- */
/* Local Variables                                                             */
/* --------------------------------------------------------------------------- */

static struct LCM_UTIL_FUNCS lcm_util = { 0 };

#define SET_RESET_PIN(v)    (lcm_util.set_reset_pin((v)))

#define UDELAY(n) (lcm_util.udelay(n))
#define MDELAY(n) (lcm_util.mdelay(n))

#define REGFLAG_DELAY              0XFD
#define REGFLAG_END_OF_TABLE       0xFE

/* --------------------------------------------------------------------------- */
/* Local Functions                                                             */
/* --------------------------------------------------------------------------- */

#define dsi_set_cmdq_V2(cmd, count, ppara, force_update) \
	lcm_util.dsi_set_cmdq_V2(cmd, count, ppara, force_update)
#define dsi_set_cmdq(pdata, queue_size, force_update) \
	lcm_util.dsi_set_cmdq(pdata, queue_size, force_update)

struct LCM_setting_table {
	unsigned cmd;
	unsigned char count;
	unsigned char para_list[64];
};

/*
 * Full power-on sequence, in vendor order:
 *   BK1 (0x10)  -> LNESET / PORCTRL / INVSEL / B0,B1
 *   BK2 (0x11)  -> B0..B8, C0..C2, D0
 *   delay 100ms
 *   BK2 gamma   -> E0..EF
 *   sleep out   -> 0x11
 *   delay 120ms
 *   display on  -> 0x29
 *
 * Note: the vendor does NOT re-unlock to another page before the E0..EF
 * gamma block, so neither do we.  Faithfully reproducing the vendor order
 * matters more than the datasheet's page map here.
 */
static struct LCM_setting_table lcm_initialization_setting[] = {

	{0xFF, 5, {0x77, 0x01, 0x00, 0x00, 0x13} },	/* CMD2 page unlock */
	{0xEF, 1, {0x08} },

	{0xFF, 5, {0x77, 0x01, 0x00, 0x00, 0x10} },	/* BK1 */
	{0xC0, 2, {0x4F, 0x00} },			/* LNESET  = 640 lines */
	{0xC1, 2, {0x10, 0x0C} },			/* PORCTRL */
	{0xC2, 2, {0x01, 0x14} },			/* INVSEL  */
	{0xCC, 1, {0x10} },
	{0xB0, 16, {0x00, 0x0B, 0x13, 0x0D, 0x10, 0x07, 0x02, 0x08,
		    0x07, 0x1F, 0x04, 0x11, 0x0F, 0x28, 0x2F, 0x1F} },
	{0xB1, 16, {0x00, 0x0C, 0x13, 0x0C, 0x10, 0x05, 0x02, 0x08,
		    0x08, 0x1E, 0x05, 0x13, 0x11, 0x27, 0x30, 0x1F} },

	{0xFF, 5, {0x77, 0x01, 0x00, 0x00, 0x11} },	/* BK2 */
	{0xB0, 1, {0x4D} },
	{0xB1, 1, {0x4D} },
	{0xB2, 1, {0x87} },
	{0xB3, 1, {0x80} },
	{0xB5, 1, {0x45} },
	{0xB7, 1, {0x85} },
	{0xB8, 1, {0x20} },
	{0xC0, 1, {0x09} },
	{0xC1, 1, {0x78} },
	{0xC2, 1, {0x78} },
	{0xD0, 1, {0x88} },

	{REGFLAG_DELAY, 100, {} },

	{0xE0, 3, {0x00, 0x00, 0x02} },
	{0xE1, 11, {0x04, 0xB0, 0x06, 0xB0, 0x05, 0xB0, 0x07, 0xB0,
		    0x00, 0x44, 0x44} },
	{0xE2, 12, {0x20, 0x20, 0x44, 0x44, 0x96, 0xA0, 0x00, 0x00,
		    0x96, 0xA0, 0x00, 0x00} },
	{0xE3, 4, {0x00, 0x00, 0x22, 0x22} },
	{0xE4, 2, {0x44, 0x44} },
	{0xE5, 16, {0x0C, 0x90, 0xB0, 0xA0, 0x0E, 0x92, 0xB0, 0xA0,
		    0x08, 0x8C, 0xB0, 0xA0, 0x0A, 0x8E, 0xB0, 0xA0} },
	{0xE6, 4, {0x00, 0x00, 0x22, 0x22} },
	{0xE7, 2, {0x44, 0x44} },
	{0xE8, 16, {0x0D, 0x91, 0xB0, 0xA0, 0x0F, 0x93, 0xB0, 0xA0,
		    0x09, 0x8D, 0xB0, 0xA0, 0x0B, 0x8F, 0xB0, 0xA0} },
	{0xE9, 2, {0x36, 0x00} },
	{0xEB, 7, {0x00, 0x00, 0xE4, 0xE4, 0x44, 0x88, 0x40} },
	{0xED, 16, {0xC1, 0xA2, 0xBF, 0x0F, 0x67, 0x45, 0xFF, 0xFF,
		    0xFF, 0xFF, 0x54, 0x76, 0xF0, 0xFB, 0x2A, 0x1C} },
	{0xEF, 6, {0x10, 0x0D, 0x04, 0x08, 0x3F, 0x1F} },

	{0xFF, 5, {0x77, 0x01, 0x00, 0x00, 0x13} },
	{0xE8, 2, {0x00, 0x0E} },
	{0xFF, 5, {0x77, 0x01, 0x00, 0x00, 0x00} },
	{0x11, 1, {0x00} },				/* sleep out */

	{REGFLAG_DELAY, 120, {} },

	{0xFF, 5, {0x77, 0x01, 0x00, 0x00, 0x13} },
	{0xE8, 2, {0x00, 0x0C} },
	{REGFLAG_DELAY, 10, {} },
	{0xE8, 2, {0x00, 0x00} },
	{0xFF, 5, {0x77, 0x01, 0x00, 0x00, 0x00} },
	{0x29, 1, {0x00} },				/* display on */

	{REGFLAG_DELAY, 20, {} },

	{REGFLAG_END_OF_TABLE, 0x00, {} }
};

/*
 * Wake-up tail: everything the vendor does from "sleep out" onwards.
 * Used by lcm_resume() instead of a full re-init so the gamma block is not
 * re-programmed on every screen-on (that causes a visible flash).
 */
static struct LCM_setting_table lcm_resume_setting[] = {
	{0xFF, 5, {0x77, 0x01, 0x00, 0x00, 0x13} },
	{0xE8, 2, {0x00, 0x0E} },
	{0xFF, 5, {0x77, 0x01, 0x00, 0x00, 0x00} },
	{0x11, 1, {0x00} },
	{REGFLAG_DELAY, 120, {} },
	{0xFF, 5, {0x77, 0x01, 0x00, 0x00, 0x13} },
	{0xE8, 2, {0x00, 0x0C} },
	{REGFLAG_DELAY, 10, {} },
	{0xE8, 2, {0x00, 0x00} },
	{0xFF, 5, {0x77, 0x01, 0x00, 0x00, 0x00} },
	{0x29, 1, {0x00} },
	{REGFLAG_DELAY, 20, {} },
	{REGFLAG_END_OF_TABLE, 0x00, {} }
};

void push_table(struct LCM_setting_table *table, unsigned int count,
		unsigned char force_update)
{
	unsigned int i;

	for (i = 0; i < count; i++) {
		unsigned int cmd = table[i].cmd;

		switch (cmd) {
		case REGFLAG_DELAY:
			MDELAY(table[i].count);
			break;
		case REGFLAG_END_OF_TABLE:
			break;
		default:
			dsi_set_cmdq_V2(cmd, table[i].count, table[i].para_list,
					force_update);
		}
	}
}

/* --------------------------------------------------------------------------- */
/* LCM Driver Implementations                                                  */
/* --------------------------------------------------------------------------- */

static void lcm_set_util_funcs(const struct LCM_UTIL_FUNCS *util)
{
	memcpy(&lcm_util, util, sizeof(struct LCM_UTIL_FUNCS));
}

static void lcm_get_params(struct LCM_PARAMS *params)
{
	memset(params, 0, sizeof(struct LCM_PARAMS));

	params->type = LCM_TYPE_DSI;

	params->width  = FRAME_WIDTH;
	params->height = FRAME_HEIGHT;
	params->density = LCM_DENSITY;

	params->physical_width    = LCM_PHYSICAL_WIDTH / 1000;
	params->physical_height   = LCM_PHYSICAL_HEIGHT / 1000;
	params->physical_width_um  = LCM_PHYSICAL_WIDTH;
	params->physical_height_um = LCM_PHYSICAL_HEIGHT;

	params->dsi.mode = SYNC_PULSE_VDO_MODE;

	params->dsi.LANE_NUM = LCM_TWO_LANE;

	params->dsi.data_format.color_order = LCM_COLOR_ORDER_RGB;
	params->dsi.data_format.trans_seq   = LCM_DSI_TRANS_SEQ_MSB_FIRST;
	params->dsi.data_format.padding     = LCM_DSI_PADDING_ON_LSB;
	params->dsi.data_format.format      = LCM_DSI_FORMAT_RGB888;

	params->dsi.PS = LCM_PACKED_PS_24BIT_RGB888;

	params->dsi.DSI_WMEM_CONTI = 0x3C;
	params->dsi.DSI_RMEM_CONTI = 0x3E;
	params->dsi.packet_size = 256;
	params->dsi.intermediat_buffer_num = 2;

	/* ---- VERIFY ON HARDWARE ------------------------------------------
	 * 480x640 @ 60Hz, 2 lanes, RGB888:
	 *   line  = 480 + 10 + 20 + 20      = 530
	 *   frame = 640 +  4 + 10 + 10      = 664
	 *   pixclk = 530 * 664 * 60         ~= 21.1 MHz
	 *   bitclk/lane = 21.1M * 24 / 2    ~= 253 Mbps
	 *   MTK PLL_CLOCK is half the DDR bit clock -> ~127 MHz
	 * Panel stays black  -> suspect LANE_NUM first (try 1 / 4).
	 * Image rolls/tears  -> trim porches.
	 * ------------------------------------------------------------------ */
	params->dsi.vertical_sync_active   = 4;
	params->dsi.vertical_backporch     = 10;
	params->dsi.vertical_frontporch    = 10;
	params->dsi.vertical_active_line   = FRAME_HEIGHT;

	params->dsi.horizontal_sync_active = 10;
	params->dsi.horizontal_backporch   = 20;
	params->dsi.horizontal_frontporch  = 20;
	params->dsi.horizontal_active_pixel = FRAME_WIDTH;

	params->dsi.PLL_CLOCK = 130;

	params->dsi.clk_lp_per_line_enable = 0;

	/* keep ESD check off during bring-up: a wrong check table on an
	 * unknown panel revision causes endless LCM reset loops
	 */
	params->dsi.esd_check_enable = 0;
	params->dsi.customization_esd_check_enable = 0;
}

static unsigned int lcm_compare_id(void)
{
	/* single-panel device - vendor LK does not gate on a read-ID either,
	 * and a wrong ID would keep the whole LCM list from matching
	 */
	return 1;
}

static void lcm_init(void)
{
	SET_RESET_PIN(0);
	MDELAY(10);
	SET_RESET_PIN(1);
	MDELAY(120);

	push_table(lcm_initialization_setting,
		   sizeof(lcm_initialization_setting) / sizeof(struct LCM_setting_table),
		   1);
}

static void lcm_suspend(void)
{
	unsigned int data_array[2];

	data_array[0] = 0x00280500;	/* display off */
	dsi_set_cmdq(data_array, 1, 1);
	MDELAY(10);
	data_array[0] = 0x00100500;	/* sleep in */
	dsi_set_cmdq(data_array, 1, 1);
	MDELAY(120);
}

static void lcm_resume(void)
{
	push_table(lcm_resume_setting,
		   sizeof(lcm_resume_setting) / sizeof(struct LCM_setting_table),
		   1);
}

struct LCM_DRIVER st7701s_wvga_boeips24_lcm_drv = {
	.name = "st7701s_wvga_boeips24",
	.set_util_funcs = lcm_set_util_funcs,
	.get_params = lcm_get_params,
	.init = lcm_init,
	.suspend = lcm_suspend,
	.resume = lcm_resume,
	.compare_id = lcm_compare_id,
};
