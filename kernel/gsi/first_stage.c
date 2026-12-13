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
 *   所以这里写一个最小替代：不用 libc，纯 ARM EABI 系统调用，
 *   静态链接，几百字节。它只做 first-stage 必须做的事：
 *     1. 起 tmpfs /dev、devpts、proc、sysfs、selinuxfs
 *     2. 挂 /system（/dev/block/mmcblk0p18，只读 ext4）
 *     3. 建 /dev/console、/dev/null 并把标准输入输出接上
 *     4. execve("/system/bin/init", {"init", "selinux_setup"})
 *   之后 A10 的 init 自己会加载 SELinux 策略、再 exec 成 second_stage，
 *   然后按 ramdisk 里的 fstab.mt6580 挂 /data /cache /metadata。
 *
 * 编译（CI 里用内核同一套交叉工具链，不链接任何库）：
 *   arm-linux-androideabi-gcc -static -nostdlib -ffreestanding -no-pie \
 *       -march=armv7-a -marm -O2 -Wl,-e,_start -o first_stage_init first_stage.c
 */

typedef unsigned int u32;

#define SYS_exit        1
#define SYS_write       4
#define SYS_open        5
#define SYS_close       6
#define SYS_mknod      14
#define SYS_mount      21
#define SYS_dup2       63
#define SYS_mkdir      39
#define SYS_execve     11
#define SYS_reboot     88

#define MS_RDONLY       1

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

static long g_out = -1;   /* 串口输出 fd（ttyS0 优先） */
static long g_kmsg = -1;  /* 后备：/dev/kmsg，内容会以内核日志形式上串口 */

static void out_open(void)
{
	long fd;

	/* 为什么 ttyS0 排在 /dev/console 前面：
	 * LK 的 cmdline 里带着 console=tty0 console=ttyMT0,921600n1，而内核
	 * 的 /dev/console 只对应"首选 console"，实测被 tty0 抢走了 ——
	 * 写 /dev/console 等于写进虚拟终端，没 fbcon 就一个字都看不见。
	 * 内核自己的 printk 会往**所有** console 打，所以我们才能看到内核日志。
	 * 结论：用户态要看到东西，必须直接打开 ttyS0。 */
	fd = sys5(SYS_open, (long)"/dev/ttyS0", 2 /*O_RDWR*/, 0, 0, 0);
	if (fd < 0)
		fd = sys5(SYS_open, (long)"/dev/ttyMT0", 2, 0, 0, 0);
	if (fd < 0)
		fd = sys5(SYS_open, (long)"/dev/console", 2, 0, 0, 0);

	if (fd >= 0) {
		sys5(SYS_dup2, fd, 1, 0, 0, 0);
		sys5(SYS_dup2, fd, 2, 0, 0, 0);
		g_out = fd;
	}

	/* 不管上面成不成，再开一个 kmsg —— 双保险 */
	g_kmsg = sys5(SYS_open, (long)"/dev/kmsg", 1 /*O_WRONLY*/, 0, 0, 0);
	if (g_kmsg < 0)
		g_kmsg = sys5(SYS_open, (long)"/dev/kmsg", 2, 0, 0, 0);
}

static void puts_(const char *s)
{
	long n = slen(s);
	if (g_out >= 0)
		sys5(SYS_write, g_out, (long)s, n, 0, 0);
	if (g_kmsg >= 0)
		sys5(SYS_write, g_kmsg, (long)s, n, 0, 0);
}

static void puthex(u32 v)
{
	char b[11];
	b[0] = '0';
	b[1] = 'x';
	for (int i = 0; i < 8; i++) {
		u32 nib = (v >> (28 - 4 * i)) & 0xf;
		b[2 + i] = (char)(nib < 10 ? '0' + nib : 'a' + nib - 10);
	}
	b[10] = '\0';
	puts_(b);
}

/* 失败只打印，不中断：某一步失败（比如重复挂载）不该让整机起不来 */
static void try_mount(const char *src, const char *dir, const char *fstype,
		      u32 flags, const char *data)
{
	long r = sys5(SYS_mount, (long)src, (long)dir, (long)fstype,
		      (long)flags, (long)data);
	if (r < 0) {
		puts_("[k5fs] mount 失败 ");
		puts_(dir);
		puts_(" err=");
		puthex((u32)(-r));
		puts_("\n");
	}
}

static void mkdir_(const char *p)
{
	if (sys5(SYS_mkdir, (long)p, 0755, 0, 0, 0) < 0) {
		/* EEXIST 正常，忽略 */
	}
}

/* old dev_t 编码：major<<8 | minor */
static void mknod_(const char *p, u32 mode, u32 dev)
{
	if (sys5(SYS_mknod, (long)p, mode, dev, 0, 0) < 0) {
		puts_("[k5fs] mknod 失败 ");
		puts_(p);
		puts_("\n");
	}
}

void _start(void)
{
	/* 1. 先把 /dev 和控制台弄起来，再干别的。
	 *    优先 devtmpfs：内核会把 /dev/console、/dev/null、/dev/ttyS0 都建好，
	 *    不用我们猜设备号。挂不上再退回 tmpfs + mknod。 */
	mkdir_("/dev");
	if (sys5(SYS_mount, (long)"devtmpfs", (long)"/dev", (long)"devtmpfs",
		 (long)0, (long)"") < 0) {
		try_mount("tmpfs", "/dev", "tmpfs", 0, "mode=0755");
		mknod_("/dev/console", 020600, (5u << 8) | 1u);
		mknod_("/dev/null", 020666, (1u << 8) | 3u);
	}
	out_open();

	puts_("[k5fs] first-stage init 启动（静态，无 libc）\n");
	puts_("[k5fs] 输出通道 fd=");
	puthex((u32)g_out);
	puts_("\n");

	/* 2. 其余基础文件系统 */
	mkdir_("/dev/pts");
	try_mount("devpts", "/dev/pts", "devpts", 0, "mode=0620");
	mkdir_("/proc");
	try_mount("proc", "/proc", "proc", 0, "");
	mkdir_("/sys");
	try_mount("sysfs", "/sys", "sysfs", 0, "");
	mkdir_("/sys/fs/selinux");
	try_mount("selinuxfs", "/sys/fs/selinux", "selinuxfs", 0, "");

	/* 3. /system：整个流程的关键一步，system 分区 = mmcblk0p18 */
	mkdir_("/system");
	try_mount("/dev/block/mmcblk0p18", "/system", "ext4", MS_RDONLY, "");
	/* 挂上了就能看到 /system/bin/init 在不在，这条日志很关键 */
	if (sys5(SYS_open, (long)"/system/bin/init", 0 /*O_RDONLY*/, 0, 0, 0) >= 0)
		puts_("[k5fs] /system 已挂载，/system/bin/init 存在\n");
	else
		puts_("[k5fs] 警告：/system 挂载后仍找不到 /system/bin/init\n");

	/* 4. 交给 A10 的 init：selinux_setup 会加载 /system/etc/selinux 的策略，
	 *    然后自己 re-exec 成 second_stage，读 /system/etc/init/hw/init.rc。 */
	puts_("[k5fs] exec /system/bin/init selinux_setup\n");

	static char a0[] = "/system/bin/init";
	static char a1[] = "selinux_setup";
	static char e0[] = "PATH=/sbin:/system/sbin:/system/bin:/system/xbin";
	static char e1[] = "ANDROID_ROOT=/system";
	static char e2[] = "ANDROID_DATA=/data";
	static char *argv[] = { a0, a1, 0 };
	static char *envp[] = { e0, e1, e2, 0 };

	long r = sys5(SYS_execve, (long)a0, (long)argv, (long)envp, 0, 0);

	/* execve 都失败了，只剩重启这一条路。把 errno 打出来：
	 * -2=ENOENT（解释器或文件不存在） -8=ENOEXEC（格式不对） -13=EACCES */
	puts_("[k5fs] exec /system/bin/init 失败 err=");
	puthex((u32)(-r));
	puts_("，稍后重启\n");
	for (volatile u32 i = 0; i < 200000000u; i++)
		;
	sys5(SYS_reboot, 0xfee1dead, 672274793, 0x1234567, 0, 0);

	for (;;)
		;
}
