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
#define SYS_nanosleep 162

#define MS_RDONLY       1
#define MS_REMOUNT     32
#define S_IFCHR     0020000
#define S_IFBLK     0060000

/* 老式 dev_t 编码：major<<8 | minor */
#define DEV_MMCBLK0         ((179u << 8) | 0u)
#define DEV_SYSTEM_P18      ((179u << 8) | 18u)   /* system 分区（LK [17]） */
#define DEV_VENDOR_P19      ((179u << 8) | 19u)   /* vendor 分区（LK [18]，新增） */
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

/* ARM32 struct timespec: { long tv_sec; long tv_nsec; } */
static void msleep_(u32 ms)
{
	u32 ts[2];
	ts[0] = ms / 1000;
	ts[1] = (ms % 1000) * 1000000u;
	sys5(SYS_nanosleep, (long)ts, 0, 0, 0, 0);
}

/* 等块设备就绪：eMMC probe 与 init 是并行异步的。实测冷启动时会出现
 *   [k5fs] MOUNT /system FAILED err=0x06 (ENXIO)
 * 紧接着 5ms 后内核才打印
 *   mmc0: new HS200 MMC card ... / mmcblk0: p1 ... p22
 * 说明 first-stage 跑得比 mmc 枚举还早，挂载必然 ENXIO。
 * 这里轮询 open() 该分区，直到设备注册成功（打开成功）或超时（最多 8s）。 */
static long wait_blk(const char *path, u32 max_ms)
{
	u32 waited = 0;
	long last = -1;
	for (;;) {
		long fd = sys5(SYS_open, (long)path, 0, 0, 0, 0);
		if (fd >= 0) {
			sys5(SYS_close, fd, 0, 0, 0, 0);
			return waited;   /* >=0: 等了多少 ms */
		}
		last = fd;
		if (waited >= max_ms)
			return last;     /* 负值: 仍失败 */
		msleep_(20);
		waited += 20;
	}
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
	mknod_("/dev/block/mmcblk0p19", S_IFBLK | 0600, DEV_VENDOR_P19);
	mkdir_("/dev/pts");
	do_mount("devpts", "/dev/pts", "devpts", 0);
	/* 2026-12-13：init 的 StartPropertyService() 要在 /dev/socket 下建
	 * property_service socket。真机的 first-stage init 会建这个目录，
	 * 我们漏了 → create_socket 失败 → PLOG(FATAL) → InitFatalReboot，
	 * 现象就是 property 加载完后静默重启（无 backtrace）。 */
	mkdir_("/dev/socket");
	mkdir_("/dev/shm");
	/* A10 init 后续 mount_all / init.rc 会用到这些挂载点，先建好。
	 * mkdir 已存在返回 EEXIST，无害。 */
	mkdir_("/data");
	mkdir_("/cache");
	mkdir_("/mnt");
	mkdir_("/mnt/vendor");
	mkdir_("/odm");
	mkdir_("/product");
	mkdir_("/proc");
	do_mount("proc", "/proc", "proc", 0);
	mkdir_("/sys");
	do_mount("sysfs", "/sys", "sysfs", 0);
	mkdir_("/sys/fs/selinux");
	r = do_mount("selinuxfs", "/sys/fs/selinux", "selinuxfs", 0);
	hexline("[k5fs] selinuxfs result=", (u32)(r < 0 ? -r : 0));

	/* ---- 2. /system ---- */
	mkdir_("/system");
	/* 先等 eMMC 枚举完（见 wait_blk 注释），否则冷启动竞态直接 ENXIO。 */
	r = wait_blk("/dev/block/mmcblk0p18", 8000);
	if (r >= 0)
		hexline("[k5fs] wait mmcblk0p18 ok ms=", (u32)r);
	else
		hexline("[k5fs] wait mmcblk0p18 FAILED err=", (u32)(-r));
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

	/* ---- 2.5 /vendor：真分区优先，tmpfs 兜底 ----
	 * 分区表已经加上 vendor（LK [18] = Linux p19，512M），所以这里先挂真分区。
	 * 挂不上（vendor 镜像还没刷 / 文件系统坏了）才退回 tmpfs 假 vendor ——
	 * 保证 SELinux 那一步无论如何都能过。
	 *
	 * GSI 的 SELinux 策略是源码形式（/system/etc/selinux/plat_sepolicy.cil
	 * + mapping/29.0.cil），init 编译前必须读到
	 * /vendor/etc/selinux/plat_sepolicy_vers.txt，缺了就
	 *   init: Unable to load SELinux policy → InitFatalReboot。
	 * secilc 命令行还要 nonplat_sepolicy.cil，且**不能是 0 字节**
	 * （实测空文件报 Failure reading file），放一行注释即可。 */
	mkdir_("/vendor");
	r = do_mount("/dev/block/mmcblk0p19", "/vendor", "ext4", 0);
	if (r < 0)
		r = do_mount("/dev/block/mmcblk0p19", "/vendor", "", 0);
	if (r < 0) {
		hexline("[k5fs] vendor p19 mount failed err=", (u32)(-r));
		r = do_mount("tmpfs", "/vendor", "tmpfs", 0);
		hexline("[k5fs] /vendor tmpfs fallback=", (u32)(r < 0 ? -r : 0));
	} else {
		say("[k5fs] /vendor mounted from mmcblk0p19\n");
	}

	/* 真分区是 rw 挂的（上面 flags=0），缺文件就补上；
	 * tmpfs 上当然每次都要写。mknod/mkdir 已存在时返回 EEXIST，无害。 */
	mkdir_("/vendor/etc");
	mkdir_("/vendor/etc/selinux");
	if (sys5(SYS_open, (long)"/vendor/etc/selinux/plat_sepolicy_vers.txt", 0, 0, 0, 0) < 0) {
		r = write_file("/vendor/etc/selinux/plat_sepolicy_vers.txt", "29.0\n", 0644);
		hexline("[k5fs] plat_sepolicy_vers.txt write=", (u32)(r < 0 ? -r : 0));
	}
	if (sys5(SYS_open, (long)"/vendor/etc/selinux/nonplat_sepolicy.cil", 0, 0, 0, 0) < 0) {
		r = write_file("/vendor/etc/selinux/nonplat_sepolicy.cil",
			       "; k5: no vendor policy on this device\n", 0644);
		hexline("[k5fs] nonplat_sepolicy.cil write=", (u32)(r < 0 ? -r : 0));
	}

	/* 2026-12-13 补全 vendor 内容。
	 *
	 * 日志证据：A10 init 起来后固定打印
	 *   Could not read properties from '/vendor/etc/selinux/vendor_property_contexts'
	 *   Could not read properties from '/vendor/etc/selinux/nonplat_property_contexts'
	 *   Couldn't load property file '/vendor/default.prop'
	 *   Couldn't load property file '/vendor/build.prop'
	 * 然后 43ms 内 PID1 直接调 reboot(2)（SyS_reboot 栈 fee1dead）。
	 * AOSP10 property_changed(): name=="sys.powerctl" → do_shutdown=true，
	 * 下个循环立即 HandlePowerctlMessage→RebootSystem，不打日志。
	 * GSI 镜像里 gsid 服务在 vendor 不成立时会 setprop sys.powerctl。
	 * 所以把 vendor 侧这几个文件补齐，给出一个"像真机"的 vendor。 */
	mkdir_("/vendor/etc/selinux");
	if (sys5(SYS_open, (long)"/vendor/etc/selinux/vendor_property_contexts", 0, 0, 0, 0) < 0) {
		/* 2026-12-19 实测教训：vendor_property_contexts 里**不能重复** plat 已定义的
		 * 前缀。之前写了 sys.powerctl / vendor. 两行，plat_property_contexts
		 * 里都有，init 当场：
		 *   Unable to serialize property contexts: Duplicate prefix match detected
		 *   → InitFatalReboot → 重启。
		 * plat 已有 `* → default_prop` 兜底，且 ro.vendor./ro.product./ro.vndk
		 * 都在 plat 里有归属，所以这里空规则占位即可（只为消除 Could not read
		 * properties 警告）。 */
		r = write_file("/vendor/etc/selinux/vendor_property_contexts",
			       "# k5: no vendor-specific property contexts (all covered by plat)\n",
			       0644);
		hexline("[k5fs] vendor_property_contexts write=", (u32)(r < 0 ? -r : 0));
	}
	if (sys5(SYS_open, (long)"/vendor/etc/selinux/nonplat_property_contexts", 0, 0, 0, 0) < 0) {
		r = write_file("/vendor/etc/selinux/nonplat_property_contexts",
			       "# k5: no nonplat vendor properties\n", 0644);
		hexline("[k5fs] nonplat_property_contexts write=", (u32)(r < 0 ? -r : 0));
	}
	if (sys5(SYS_open, (long)"/vendor/default.prop", 0, 0, 0, 0) < 0) {
		r = write_file("/vendor/default.prop",
			       "# k5 vendor default props\n"
			       "ro.vendor.build.version.release=10\n",
			       0644);
		hexline("[k5fs] vendor/default.prop write=", (u32)(r < 0 ? -r : 0));
	}
	if (sys5(SYS_open, (long)"/vendor/build.prop", 0, 0, 0, 0) < 0) {
		r = write_file("/vendor/build.prop",
			       "# k5 minimal vendor build.prop\n"
			       "ro.vendor.build.version.release=10\n"
			       "ro.vendor.build.version.sdk=29\n"
			       "ro.vendor.build.fingerprint=Android/k5_vendor/k5:10/QQ3A.200805.001/k5:userdebug/test-keys\n"
			       "ro.product.vendor.brand=Android\n"
			       "ro.product.vendor.device=k5\n"
			       "ro.product.vendor.manufacturer=k5\n"
			       "ro.product.vendor.model=K5\n"
			       /* 2026-12-19 实测：init second stage 过完 property 加载后，
				* 在 property_initialize_ro_product_props() 打完
				*   Setting product property ro.product.brand to 'Android'
				* 40ms 内直接 reboot（无任何 fatal/backtrace/错误日志）。
				* 先把 5 个 ro.product.* 基属性 + ro.build.fingerprint 预置好，
				* 让该函数和 property_derive_build_fingerprint() 整个空转，
				* 看启动能否越过这个点。 */
			       "ro.product.brand=Android\n"
			       "ro.product.device=k5\n"
			       "ro.product.manufacturer=k5\n"
			       "ro.product.model=K5\n"
			       "ro.product.name=k5\n"
			       "ro.build.fingerprint=Android/k5/k5:10/QQ3A.200805.001/k5:userdebug/test-keys\n"
			       "ro.vndk.version=27\n", 0644);
		hexline("[k5fs] vendor/build.prop write=", (u32)(r < 0 ? -r : 0));
	}

	/* 补完文件再转只读，避免 A10 把 vendor 当可写分区反复折腾 eMMC。
	 * MS_REMOUNT|MS_RDONLY；失败也不致命（fstab 里 vendor 不参与 mount_all）。 */
	r = sys5(SYS_mount, (long)"/dev/block/mmcblk0p19", (long)"/vendor", (long)"ext4",
		 (long)(MS_REMOUNT | MS_RDONLY), (long)"");
	hexline("[k5fs] /vendor remount ro err=", (u32)(r < 0 ? -r : 0));

	/* ---- 2.6 /apex ----
	 * 2026-12-20 实锤：A10 second-stage init 在 StartPropertyService 之后调用
	 *   SetupMountNamespaces() —— mount_namespace.cpp 里第一步 MakeShared("/",true)，
	 *   第二步 MakePrivate("/apex") = mount(NULL, "/apex", NULL, MS_PRIVATE, NULL)。
	 * 内核 do_change_type() 要求目标必须是挂载点根（dentry == mnt_root），
	 * 而我们的 ramdisk rootfs 连 /apex 目录都没有 → 返回 false →
	 *   PLOG(FATAL) << "SetupMountNamespaces failed"  (init.cpp:765)
	 *   → InitAborter → InitFatalReboot → reboot(RESTART2,"recovery") 死循环。
	 * 证据：K5DBG3 栈返回地址 0x365eb（base 0x7f5bc000）= init.cpp:765 的
	 *   FATAL 块；K5DBG5 里 fork flags=3d0f00（PropertyServiceThread）后
	 *   1.9ms 紧接 flags=1200011（InitFatalReboot）。
	 * 真机 first-stage init 也会把 /apex 挂成 tmpfs 挂载点，这里照做。 */
	mkdir_("/apex");
	r = do_mount("tmpfs", "/apex", "tmpfs", 0);
	hexline("[k5fs] /apex tmpfs err=", (u32)(r < 0 ? -r : 0));

	/* ---- 3. 交给 A10 的 init ---- */
	say("[k5fs] exec /system/bin/init selinux_setup\n");

	static char a0[] = "/system/bin/init";
	static char a1[] = "selinux_setup";
	static char e0[] = "PATH=/sbin:/system/sbin:/system/bin:/system/xbin";
	static char e1[] = "ANDROID_ROOT=/system";
	static char e2[] = "ANDROID_DATA=/data";
	/* 2026-12-13 实测：A10 init 进 SecondStageMain 后第一件事之一就是
	 *   property_set("ro.boottime.init", getenv("INIT_STARTED_AT"));
	 *   property_set("ro.boottime.init.selinux", getenv("INIT_SELINUX_TOOK"));
	 * （init.cpp:655/656）。bionic 的 property_set 内部会对 value 做 strlen，
	 * 传 NULL 就是 NULL 解引用 —— 现场栈：
	 *   #04 libc.so strlen_a15+68
	 *   #05 init SecondStageMain+1688
	 * 然后 InstallRebootSignalHandlers 抓到 SIGSEGV → InitFatalReboot。
	 * 这两个变量本该由**设备自己的** first-stage init 设好，GSI 里没有，
	 * 只能在这里补。值给 0 即可（只是 boottime 属性，不参与逻辑）。 */
	static char e3[] = "INIT_STARTED_AT=0";
	static char e4[] = "INIT_SELINUX_TOOK=0";
	static char *argv[] = { a0, a1, 0 };
	static char *envp[] = { e0, e1, e2, e3, e4, 0 };

	r = sys5(SYS_execve, (long)a0, (long)argv, (long)envp, 0, 0);
	hexline("[k5fs] EXEC FAILED err=", (u32)(-r));

	/* execve 都失败了，只剩重启这一条路（-2 ENOENT / -8 ENOEXEC / -13 EACCES） */
	for (volatile u32 i = 0; i < 100000000u; i++)
		;
	sys5(SYS_reboot, 0xfee1dead, 672274793, 0x1234567, 0, 0);

	for (;;)
		;
}
