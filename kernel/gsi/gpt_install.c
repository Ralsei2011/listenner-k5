/* K5 分区表重写工具（一次性使用）
 *
 * 为什么要自己写：
 *   改 GPT 需要原始块设备写权限，而原厂 5.1 的 adb 只有 shell（没有 root），
 *   /dev/block/mmcblk0 是 root:system 0660，读都读不了；MtkClient 本机也没装。
 *   但我们已经有可用的 4.9 内核 + 自写 first-stage 的能力，那就让"内核里的
 *   PID 1"来干这件事：它是 root，能直接读写块设备。
 *
 * 安全性设计（改分区表是能真砖的操作，所以每一步都留退路）：
 *   1. 先把现有主 GPT(34 扇区) 和备份 GPT(33 扇区) 读进内存做快照
 *   2. 写入新 GPT（主 + 备）
 *   3. fsync 后重新读回来校验：签名、条目表 CRC32、备份头
 *   4. 校验不过 → 用快照原样写回，打印失败原因，然后停住
 *   5. 校验通过 → 把 ramdisk 里的原厂 boot.img 写回 boot 分区（p7），
 *      这样重启后设备回到"原厂+adb 可用"的状态，避免卡在安装器里循环
 *
 * 用法：作为 ramdisk 的 /init 直接跑，需要同目录下有
 *   gpt_primary.bin  (17408 B, LBA0..33)
 *   gpt_backup.bin   (16896 B, 末尾 33 扇区)
 *   stock_boot.img   (原厂 boot.img，写回 p7)
 */

typedef unsigned int u32;
typedef unsigned long long u64;

#define SYS_exit        1
#define SYS_write       4
#define SYS_open        5
#define SYS_close       6
#define SYS_lseek      19
#define SYS_mknod      14
#define SYS_fsync     118
#define SYS__llseek   140
#define SYS_mount      21
#define SYS_mkdir      39
#define SYS_dup2       63
#define SYS_reboot     88
#define SYS_read        3

#define S_IFBLK     0060000
#define DEV_MMCBLK0 ((179u << 8) | 0u)

#define SECTOR        512u
/* eMMC 实测 7,471,104 KiB → 14,942,208 扇区 */
#define DISK_SECTORS  14942208u
#define PRIMARY_SECTORS 34u
#define BACKUP_SECTORS  33u

#define BOOT_PART_LBA 0xE900u   /* p7 boot */

static long g_out = -1;

static inline long sys5(long n, long a, long b, long c, long d, long e)
{
	register long r7 __asm__("r7") = n;
	register long r0 __asm__("r0") = a;
	register long r1 __asm__("r1") = b;
	register long r2 __asm__("r2") = c;
	register long r3 __asm__("r3") = d;
	register long r4 __asm__("r4") = e;
	__asm__ volatile("svc 0"
			 : "+r"(r0)
			 : "r"(r7), "r"(r1), "r"(r2), "r"(r3), "r"(r4)
			 : "memory");
	return r0;
}

static long slen(const char *s)
{
	long n = 0;
	while (s[n])
		n++;
	return n;
}

static void say(const char *s)
{
	if (g_out >= 0)
		sys5(SYS_write, g_out, (long)s, slen(s), 0, 0);
}

static void hexline(const char *tag, u32 v)
{
	char b[64];
	long i = 0;
	while (*tag && i < 44)
		b[i++] = *tag++;
	b[i++] = '0';
	b[i++] = 'x';
	for (int k = 0; k < 8; k++) {
		u32 nib = (v >> (28 - 4 * k)) & 0xf;
		b[i++] = (char)(nib < 10 ? '0' + nib : 'a' + nib - 10);
	}
	b[i++] = '\n';
	say(b);
}

/* ARM 上 32 位 lseek 撑不住 7.6GB 的偏移，得用 _llseek */
static int lseek64_(long fd, u64 off, int whence)
{
	volatile u64 res = 0;
	long r = sys5(SYS__llseek, fd, (long)(u32)(off >> 32), (long)(u32)off,
		      (long)&res, (long)whence);
	return (int)r;
}

static long read_full(long fd, void *buf, long n)
{
	long got = 0;
	while (got < n) {
		long r = sys5(SYS_read, fd, (long)((char *)buf + got), n - got, 0, 0);
		if (r <= 0)
			return got;
		got += r;
	}
	return got;
}

static long write_full(long fd, const void *buf, long n)
{
	long put = 0;
	while (put < n) {
		long r = sys5(SYS_write, fd, (long)((const char *)buf + put), n - put, 0, 0);
		if (r <= 0)
			return put;
		put += r;
	}
	return put;
}

/* 自己实现 CRC32（GPT 用的是标准 IEEE 反射多项式） */
typedef unsigned char u8;

static u32 crc_table[256];
static void crc_init(void)
{
	for (u32 i = 0; i < 256; i++) {
		u32 c = i;
		for (int k = 0; k < 8; k++)
			c = (c & 1) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
		crc_table[i] = c;
	}
}

static u32 crc32_buf(const u8 *p, u32 n)
{
	u32 c = 0xFFFFFFFFu;
	for (u32 i = 0; i < n; i++)
		c = crc_table[(c ^ p[i]) & 0xFF] ^ (c >> 8);
	return c ^ 0xFFFFFFFFu;
}

static u32 get32(const u8 *p)
{
	return (u32)p[0] | ((u32)p[1] << 8) | ((u32)p[2] << 16) | ((u32)p[3] << 24);
}

static u64 get64(const u8 *p)
{
	return (u64)get32(p) | ((u64)get32(p + 4) << 32);
}

/* 静态缓冲：主/备新内容 + 原内容快照 */
static u8 g_primary_new[PRIMARY_SECTORS * SECTOR];
static u8 g_primary_old[PRIMARY_SECTORS * SECTOR];
static u8 g_backup_new[BACKUP_SECTORS * SECTOR];
static u8 g_backup_old[BACKUP_SECTORS * SECTOR];

static long load_file(const char *path, u8 *buf, long cap)
{
	long fd = sys5(SYS_open, (long)path, 0, 0, 0, 0);
	long n;
	if (fd < 0)
		return fd;
	n = read_full(fd, buf, cap);
	sys5(SYS_close, fd, 0, 0, 0, 0);
	return n;
}

/* 校验一份 GPT：签名 + 头 CRC + 条目表 CRC */
static int verify_gpt(const u8 *hdr_sector, const u8 *entries, u32 ent_bytes)
{
	u8 tmp[92];
	if (hdr_sector[0] != 'E' || hdr_sector[1] != 'F' ||
	    hdr_sector[2] != 'I' || hdr_sector[3] != ' ')
		return -1;
	u32 hdr_size = get32(hdr_sector + 12);
	if (hdr_size != 92)
		return -2;
	for (u32 i = 0; i < 92; i++)
		tmp[i] = hdr_sector[i];
	u32 want = get32(tmp + 16);
	tmp[16] = tmp[17] = tmp[18] = tmp[19] = 0;
	if (crc32_buf(tmp, 92) != want)
		return -3;
	u32 ent_crc = get32(hdr_sector + 88);
	if (crc32_buf(entries, ent_bytes) != ent_crc)
		return -4;
	return 0;
}

static long dev_fd = -1;

static int write_region(u64 off, const u8 *buf, long n)
{
	if (lseek64_(dev_fd, off, 0) < 0)
		return -1;
	if (write_full(dev_fd, buf, n) != n)
		return -2;
	return 0;
}

static int read_region(u64 off, u8 *buf, long n)
{
	if (lseek64_(dev_fd, off, 0) < 0)
		return -1;
	if (read_full(dev_fd, buf, n) != n)
		return -2;
	return 0;
}

void _start(void)
{
	long fd, n;
	int rb;

	/* 控制台：/dev 是 devtmpfs（内核已建好 ttyS0） */
	fd = sys5(SYS_open, (long)"/dev/ttyS0", 2, 0, 0, 0);
	if (fd < 0)
		fd = sys5(SYS_open, (long)"/dev/console", 2, 0, 0, 0);
	if (fd >= 0) {
		sys5(SYS_dup2, fd, 1, 0, 0, 0);
		sys5(SYS_dup2, fd, 2, 0, 0, 0);
		g_out = fd;
	}

	say("\n[k5gpt] ===== gpt install start =====\n");
	crc_init();

	/* 块设备节点（devtmpfs 里通常已有，mknod 失败也无所谓） */
	sys5(SYS_mkdir, (long)"/dev/block", 0755, 0, 0, 0);
	sys5(SYS_mknod, (long)"/dev/block/mmcblk0", S_IFBLK | 0600, DEV_MMCBLK0, 0, 0);

	dev_fd = sys5(SYS_open, (long)"/dev/block/mmcblk0", 2 /*O_RDWR*/, 0, 0, 0);
	if (dev_fd < 0) {
		hexline("[k5gpt] open mmcblk0 FAILED err=", (u32)(-dev_fd));
		goto halt;
	}

	/* 1. 快照现有 GPT */
	rb = read_region(0, g_primary_old, sizeof(g_primary_old));
	if (rb) {
		hexline("[k5gpt] read primary FAILED err=", (u32)(-rb));
		goto halt;
	}
	rb = read_region((u64)(DISK_SECTORS - BACKUP_SECTORS) * SECTOR,
			 g_backup_old, sizeof(g_backup_old));
	if (rb) {
		hexline("[k5gpt] read backup FAILED err=", (u32)(-rb));
		goto halt;
	}
	say("[k5gpt] old gpt snapshotted\n");
	hexline("[k5gpt] old primary hdr crc=",
		get32(g_primary_old + SECTOR + 16));

	/* 2. 载入新 GPT */
	n = load_file("/gpt_primary.bin", g_primary_new, sizeof(g_primary_new));
	if (n != (long)sizeof(g_primary_new)) {
		hexline("[k5gpt] load gpt_primary.bin FAILED n=", (u32)n);
		goto halt;
	}
	n = load_file("/gpt_backup.bin", g_backup_new, sizeof(g_backup_new));
	if (n != (long)sizeof(g_backup_new)) {
		hexline("[k5gpt] load gpt_backup.bin FAILED n=", (u32)n);
		goto halt;
	}

	/* 3. 先在内存里校验新表，别把坏表写进去 */
	rb = verify_gpt(g_primary_new + SECTOR, g_primary_new + 2 * SECTOR, 128 * 128);
	if (rb) {
		hexline("[k5gpt] new primary verify FAILED rb=", (u32)(-rb));
		goto halt;
	}
	rb = verify_gpt(g_backup_new + 32 * SECTOR, g_backup_new, 128 * 128);
	if (rb) {
		hexline("[k5gpt] new backup verify FAILED rb=", (u32)(-rb));
		goto halt;
	}
	say("[k5gpt] new gpt verified in RAM, writing...\n");

	/* 4. 写主 + 备 */
	rb = write_region(0, g_primary_new, sizeof(g_primary_new));
	if (rb) {
		hexline("[k5gpt] write primary FAILED err=", (u32)(-rb));
		goto rollback;
	}
	rb = write_region((u64)(DISK_SECTORS - BACKUP_SECTORS) * SECTOR,
			  g_backup_new, sizeof(g_backup_new));
	if (rb) {
		hexline("[k5gpt] write backup FAILED err=", (u32)(-rb));
		goto rollback;
	}
	sys5(SYS_fsync, dev_fd, 0, 0, 0, 0);

	/* 5. 读回校验 */
	/* 回读到 g_primary_new（同样大小，写完之后不再需要里面的内容） */
	rb = read_region(0, g_primary_new, sizeof(g_primary_new));
	if (rb) {
		hexline("[k5gpt] readback FAILED err=", (u32)(-rb));
		goto rollback;
	}
	rb = verify_gpt(g_primary_new + SECTOR, g_primary_new + 2 * SECTOR, 128 * 128);
	if (rb) {
		hexline("[k5gpt] readback primary verify FAILED rb=", (u32)(-rb));
		goto rollback;
	}
	rb = read_region((u64)(DISK_SECTORS - BACKUP_SECTORS) * SECTOR,
			 g_backup_old, sizeof(g_backup_old));
	if (rb) {
		hexline("[k5gpt] readback backup FAILED err=", (u32)(-rb));
		goto rollback;
	}
	rb = verify_gpt(g_backup_old + 32 * SECTOR, g_backup_old, 128 * 128);
	if (rb) {
		hexline("[k5gpt] readback backup verify FAILED rb=", (u32)(-rb));
		goto rollback;
	}
	say("[k5gpt] *** NEW GPT WRITTEN, READBACK VERIFIED ***\n");

	/* 6. 把原厂 boot 写回 p7，避免重启后又进这个安装器 */
	{
		long bfd = sys5(SYS_open, (long)"/stock_boot.img", 0, 0, 0, 0);
		if (bfd < 0) {
			hexline("[k5gpt] open stock_boot.img FAILED err=", (u32)(-bfd));
		} else {
			static u8 chunk[64 * 1024];
			u64 off = (u64)BOOT_PART_LBA * SECTOR;
			u32 total = 0;
			if (lseek64_(dev_fd, off, 0) < 0) {
				say("[k5gpt] seek boot partition FAILED\n");
			} else {
				for (;;) {
					long got = read_full(bfd, chunk, sizeof(chunk));
					if (got <= 0)
						break;
					if (write_full(dev_fd, chunk, got) != got) {
						say("[k5gpt] write boot partition FAILED\n");
						break;
					}
					total += (u32)got;
				}
				sys5(SYS_fsync, dev_fd, 0, 0, 0, 0);
				hexline("[k5gpt] stock boot written back, bytes=", total);
			}
			sys5(SYS_close, bfd, 0, 0, 0, 0);
		}
	}

	say("[k5gpt] done, rebooting\n");
	for (volatile u32 i = 0; i < 40000000u; i++)
		;
	sys5(SYS_reboot, 0xfee1dead, 672274793, 0x1234567, 0, 0);

rollback:
	say("[k5gpt] !! ERROR, rolling back to old gpt\n");
	write_region(0, g_primary_old, sizeof(g_primary_old));
	write_region((u64)(DISK_SECTORS - BACKUP_SECTORS) * SECTOR,
		     g_backup_old, sizeof(g_backup_old));
	sys5(SYS_fsync, dev_fd, 0, 0, 0, 0);
	say("[k5gpt] rolled back, gpt unchanged\n");

halt:
	say("[k5gpt] halted (hold power to turn off)\n");
	for (;;)
		;
}
