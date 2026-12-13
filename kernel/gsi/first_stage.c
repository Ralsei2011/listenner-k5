/* K5 GSI first-stage init（Android 10 用）
 *
 * 为什么要自己写：
 *   Android 10 的 first-stage init 必须在 /system 挂载之前就跑起来，可 GSI 里
 *   的 /system/bin/init 是动态链接的 —— PT_INTERP 指向
 *   /system/bin/bootstrap/linker，还 NEEDED 了 libbase/libfs_mgr/libbinder
 *   等 23 个库，这些库全在 /system/lib 下面。也就是说它天然只能当第二阶段用。
 *   真正的 first-stage init 是每台设备自己的 ramdisk 里那份静态程序，phh 的
 *   GSI 里不带（GT 上也不应该有）。
 *
 *   所以这里写一个最小替代：不用 libc，纯 ARM EABI 系统调用，静态链接。
 *   它只做 first-stage 必须做的事：
 *     1. 起 /dev（devtmpfs，失败则 tmpfs + 手工 mknod）
 *     2. 挂 proc / sysfs / selinuxfs
 *     3. 挂 /system = /dev/block/mmcblk0p18（只读 ext4）
 *     4. execve("/system/bin/init", {"init", "selinux_setup"})
 *   之后 A10 的 init 自己会加载 SELinux 策略、再 exec 成 second_stage，
 *   然后按 ramdisk 里的 fstab.mt6580 挂 /data /cache /metadata。
 *
 * 2026-12-13 实测踩过的两个坑（都写进代码里了）：
 *   - /dev/console 被 LK 的 console=tty0 抢走，用户态写它等于写黑洞，
 *     必须直接打开 /dev/ttyS0；另写一份到 /dev/kmsg 双保险。
 *   - 没有 devtmpfs 时 /dev 里连块设备节点都没有，mount 直接 ENOENT(-2)，
 *     所以 system 的节点要自己 mknod（mmcblk0p18 = 179:18）。
 *
 * 编译（CI 里用内核同一套交叉工具链，不链接任何库）：
 *   gcc -c -std=gnu99 -O2 -march=armv7-a -marm -ffreestanding -fno-pic \
 *       -fno-builtin -fno-unwind-tables -fno-asynchronous-unwind-tables
 *   ld -static -e _start -Ttext=0x8000
 */

typedef unsigned int u32;

#define SYS_exit        1
#define SYS_write       4
#define SYS_open        5
#define SYS_close       6
#define SYS_execve     11
#define SYS_mknod      14
#define SYS_mount      21
#define SYS_mkdir      39
#define SYS_dup2       63
#define SYS_reboot     88

#define MS_RDONLY       1
#define S_IFCHR     0020000
#define S_IFBLK     0060000

/* 老式 dev_t 编码：major<<8 | minor */
#define DEV_MMCBLK0         ((179u << 8) | 0u)
#define DEV_SYSTEM_P18      ((179u << 8) | 18u)   /* system 分区 */
#define DEV_CONSOLE         ((5u << 8) | 1u)
#define DEV_NULL            ((1u << 8) | 3u)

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

static long g_out = -1;   /* 串口（ttyS0） */
static long g_kmsg = -1;  /* 后备：内核日志 */

static void wr(long fd, const char *s, long n)
{
	if (fd >= 0)
		sys5(SYS_write, fd, (long)s, n, 0, 0);
}

/* 一行输出 = 一次 write，尽量减少和内核 printk 的交叉（同一个串口） */
static void say(const char *s)
{
	long n = slen(s);
	wr(g_out, s, n);
	wr(g_kmsg, s, n);
}

static void hexline(const char *tag, u32 v)
{
	char b[64];
	long i = 0;
	while (*tag && i < 40)
		b[i++] = *tag++;
	b[i++] = '0';
	b[i++] = 'x';
	for (int k = 0; k < 8; k++) {
		u32 nib = (v >> (28 - 4 * k)) & 0xf;
		b[i++] = (char)(nib < 10 ? '0' + nib : 'a' + nib - 10);
	}
	b[i++] = '\n';
	b[i] = '\0';
	say(b);
}

static void out_open(void)
{
	long fd;

	fd = sys5(SYS_open, (long)"/dev/ttyS0", 2, 0, 0, 0);
	if (fd < 0)
		fd = sys5(SYS_open, (long)"/dev/console", 2, 0, 0, 0);
	if (fd >= 0) {
		sys5(SYS_dup2, fd, 1, 0, 0, 0);
		sys5(SYS_dup2, fd, 2, 0, 0, 0);
		g_out = fd;
	}
	g_kmsg = sys5(SYS_open, (long)"/dev/kmsg", 1, 0, 0, 0);
	if (g_kmsg < 0)
		g_kmsg = sys5(SYS_open, (long)"/dev/kmsg", 2, 0, 0, 0);
}

static long do_mount(const char *src, const char *dir, const char *fs,
		     u32 flags)
{
	return sys5(SYS_mount, (long)src, (long)dir, (long)fs, (long)flags,
		    (long)"");
}

static void mkdir_(const char *p)
{
	sys5(SYS_mkdir, (long)p, 0755, 0, 0, 0);
}

static void mknod_(const char *p, u32 mode, u32 dev)
{
	if (sys5(SYS_mknod, (long)p, mode, dev, 0, 0) < 0) {
		say("[k5fs] mknod failed: ");
		say(p);
		say("\n");
	}
}

/* O_WRONLY|O_CREAT|O_TRUNC */
#define OPEN_WCREATE 0x241

static long write_file(const char *path, const char *content, u32 mode)
{
	long fd = sys5(SYS_open, (long)path, OPEN_WCREATE, (long)mode, 0, 0);
	long n = slen(content);
	if (fd < 0)
		return fd;
	sys5(SYS_write, fd, (long)content, n, 0, 0);
	sys5(SYS_close, fd, 0, 0, 0, 0);
	return 0;
}

void _start(void)
{
	long r;

	/* ---- 1. /dev ---- */
	mkdir_("/dev");
	r = do_mount("devtmpfs", "/dev", "devtmpfs", 0);
	if (r < 0) {
		say("[k5fs] devtmpfs failed, fallback to tmpfs\n");
		do_mount("tmpfs", "/dev", "tmpfs", 0);
	}
	out_open();
	say("[k5fs] first-stage init up\n");
	hexline("[k5fs] devtmpfs result=", (u32)(r < 0 ? -r : 0));

	/* 没有 devtmpfs 时 /dev 里连块设备都没有，mount 会 ENOENT。
	 * 节点自己建：mmcblk0 = 179:0，system = mmcblk0p18 = 179:18。
	 * 已存在时 mknod 返回 EEXIST，无害。 */
	mkdir_("/dev/block");
	mknod_("/dev/block/mmcblk0", S_IFBLK | 0600, DEV_MMCBLK0);
	mknod_("/dev/block/mmcblk0p18", S_IFBLK | 0600, DEV_SYSTEM_P18);
	mkdir_("/dev/pts");
	do_mount("devpts", "/dev/pts", "devpts", 0);
	mkdir_("/proc");
	do_mount("proc", "/proc", "proc", 0);
	mkdir_("/sys");
	do_mount("sysfs", "/sys", "sysfs", 0);
	mkdir_("/sys/fs/selinux");
	r = do_mount("selinuxfs", "/sys/fs/selinux", "selinuxfs", 0);
	hexline("[k5fs] selinuxfs result=", (u32)(r < 0 ? -r : 0));

	/* ---- 2. /system ---- */
	mkdir_("/system");
	r = do_mount("/dev/block/mmcblk0p18", "/system", "ext4", MS_RDONLY);
	if (r < 0) {
		hexline("[k5fs] MOUNT /system FAILED err=", (u32)(-r));
		/* 退一步：不指定 fstype，让内核自己认 */
		r = do_mount("/dev/block/mmcblk0p18", "/system", "", MS_RDONLY);
		hexline("[k5fs] retry (auto fstype) err=", (u32)(r < 0 ? -r : 0));
	} else {
		say("[k5fs] /system mounted (ext4 ro)\n");
	}

	if (sys5(SYS_open, (long)"/system/bin/init", 0, 0, 0, 0) >= 0)
		say("[k5fs] /system/bin/init found\n");
	else
		say("[k5fs] /system/bin/init NOT found\n");

	/* ---- 2.5 假的 /vendor ----
	 * 这台机器没有 vendor 分区，而 GSI 的 SELinux 策略是源码形式
	 * （/system/etc/selinux/plat_sepolicy.cil + mapping/29.0.cil），
	 * init 走编译路线前必须先读到 /vendor/etc/selinux/plat_sepolicy_vers.txt
	 * 才知道按哪个版本编译。实测缺这个文件就直接
	 *   init: Unable to load SELinux policy → InitFatalReboot
	 * 所以这里用 tmpfs 造一个最小 /vendor，只放这一个文件。 */
	mkdir_("/vendor");
	r = do_mount("tmpfs", "/vendor", "tmpfs", 0);
	hexline("[k5fs] /vendor tmpfs result=", (u32)(r < 0 ? -r : 0));
	mkdir_("/vendor/etc");
	mkdir_("/vendor/etc/selinux");
	r = write_file("/vendor/etc/selinux/plat_sepolicy_vers.txt", "29.0\n", 0644);
	hexline("[k5fs] plat_sepolicy_vers.txt write=", (u32)(r < 0 ? -r : 0));

	/* init 编译策略时会把 /system/bin/secilc 跑起来，命令行里带
	 *   /vendor/etc/selinux/nonplat_sepolicy.cil
	 * 本机没有 vendor 分区，也就没有这份"非平台策略"。
	 * 实测空文件不行：secilc 报 Failure reading file（0 字节读不了），
	 * 所以放一行注释 —— 非空、且不定义任何规则，等于"vendor 侧没有策略"。 */
	r = write_file("/vendor/etc/selinux/nonplat_sepolicy.cil",
		       "; k5: no vendor policy on this device\n", 0644);
	hexline("[k5fs] nonplat_sepolicy.cil write=", (u32)(r < 0 ? -r : 0));

	/* ---- 3. 交给 A10 的 init ---- */
	say("[k5fs] exec /system/bin/init selinux_setup\n");

	static char a0[] = "/system/bin/init";
	static char a1[] = "selinux_setup";
	static char e0[] = "PATH=/sbin:/system/sbin:/system/bin:/system/xbin";
	static char e1[] = "ANDROID_ROOT=/system";
	static char e2[] = "ANDROID_DATA=/data";
	static char *argv[] = { a0, a1, 0 };
	static char *envp[] = { e0, e1, e2, 0 };

	r = sys5(SYS_execve, (long)a0, (long)argv, (long)envp, 0, 0);
	hexline("[k5fs] EXEC FAILED err=", (u32)(-r));

	/* execve 都失败了，只剩重启这一条路（-2 ENOENT / -8 ENOEXEC / -13 EACCES） */
	for (volatile u32 i = 0; i < 100000000u; i++)
		;
	sys5(SYS_reboot, 0xfee1dead, 672274793, 0x1234567, 0, 0);

	for (;;)
		;
}
