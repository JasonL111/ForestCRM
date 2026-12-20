/*
 * forest's AppImage runtime (type 2 compatible).
 *
 * This ELF program is the start of forest-<version>-x86_64.AppImage; the
 * squashfs image of the app follows right after it.  Run, it mounts that
 * image read-only with FUSE 3 (libfuse 3 and squashfuse are linked in
 * statically, so libfuse2 is not needed; only the system's fusermount3 is)
 * and runs AppRun from it.  The mount goes away when forest and everything
 * it started have exited.
 *
 * Without FUSE (no /dev/fuse, no fusermount3), or with
 * APPIMAGE_EXTRACT_AND_RUN=1, it unpacks the image into a private folder in
 * $TMPDIR, runs it from there and deletes the folder afterwards.
 *
 *   --appimage-extract     unpack into ./squashfs-root and exit
 *   --appimage-offset      print where the squashfs image starts
 *   --appimage-version     print this runtime's version
 *   --appimage-help        this list
 *
 * It never uses the network, and needs no root.  Written for forest; the
 * on-disk format (ELF + magic "AI\x02" at byte 8 + squashfs) is the AppImage
 * type 2 format, so AppImage tools recognise the file.
 */
#define _GNU_SOURCE
#include <elf.h>
#include <errno.h>
#include <fcntl.h>
#include <ftw.h>
#include <limits.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#include <squashfuse/ll.h>
#include <squashfuse/traverse.h>
#include <squashfuse/util.h>

#define RUNTIME_VERSION "forest-runtime 1"

static void die(const char *msg) {
    fprintf(stderr, "forest: %s\n", msg);
    exit(127);
}

/* ------------------------------------------------------------ the image */
static off_t elf_size(const char *path) {
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return -1;
    Elf64_Ehdr eh;
    ssize_t n = pread(fd, &eh, sizeof eh, 0);
    off_t size = -1;
    if (n == (ssize_t)sizeof eh && memcmp(eh.e_ident, ELFMAG, SELFMAG) == 0 &&
        eh.e_ident[EI_CLASS] == ELFCLASS64) {
        size = (off_t)eh.e_shoff + (off_t)eh.e_shentsize * eh.e_shnum;
        char magic[4];
        if (pread(fd, magic, 4, size) != 4 || memcmp(magic, "hsqs", 4) != 0)
            size = -1;
    }
    close(fd);
    return size;
}

/* ------------------------------------------------------------ unpacking */
static int write_file(sqfs *fs, sqfs_inode *inode, const char *path, mode_t mode) {
    int fd = open(path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd < 0)
        return -1;
    static char buf[1 << 20];
    uint64_t size = inode->xtra.reg.file_size, pos = 0;
    while (pos < size) {
        sqfs_off_t want = (sqfs_off_t)(size - pos < sizeof buf ? size - pos : sizeof buf);
        sqfs_off_t got = want;
        if (sqfs_read_range(fs, inode, (sqfs_off_t)pos, &got, buf) != SQFS_OK || got <= 0)
            goto fail;
        for (sqfs_off_t done = 0; done < got;) {
            ssize_t w = write(fd, buf + done, (size_t)(got - done));
            if (w < 0) {
                if (errno == EINTR)
                    continue;
                goto fail;
            }
            done += w;
        }
        pos += (uint64_t)got;
    }
    if (fchmod(fd, mode & 07755) != 0)
        goto fail;
    return close(fd);
fail:
    close(fd);
    return -1;
}

static int safe_rel(const char *p) {
    if (p[0] == '/' || p[0] == '\0')
        return 0;
    for (const char *s = p; *s;) {
        const char *e = strchrnul(s, '/');
        if ((e - s == 2 && s[0] == '.' && s[1] == '.') || e == s)
            return 0;
        s = *e ? e + 1 : e;
    }
    return 1;
}

/* Unpack the whole image into dest (which must exist and be empty). */
static int extract(const char *image, off_t offset, const char *dest) {
    sqfs fs;
    if (sqfs_open_image(&fs, image, (size_t)offset) != SQFS_OK)
        return -1;
    sqfs_traverse trv;
    if (sqfs_traverse_open(&trv, &fs, sqfs_inode_root(&fs)) != SQFS_OK)
        return -1;
    int dfd = open(dest, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dfd < 0 || fchdir(dfd) != 0)
        return -1;
    sqfs_err err = SQFS_OK;
    int rc = 0;
    while (rc == 0 && sqfs_traverse_next(&trv, &err)) {
        if (trv.dir_end)
            continue;
        if (!safe_rel(trv.path)) {
            rc = -1;
            break;
        }
        sqfs_inode inode;
        if (sqfs_inode_get(&fs, &inode, sqfs_dentry_inode(&trv.entry)) != SQFS_OK) {
            rc = -1;
            break;
        }
        mode_t mode = inode.base.mode;
        if (S_ISDIR(mode)) {
            rc = mkdir(trv.path, (mode & 0755) | 0700);
        } else if (S_ISREG(mode)) {
            rc = write_file(&fs, &inode, trv.path, mode);
        } else if (S_ISLNK(mode)) {
            char target[PATH_MAX];
            size_t size = sizeof target;
            if (sqfs_readlink(&fs, &inode, target, &size) != SQFS_OK)
                rc = -1;
            else
                rc = symlink(target, trv.path);
        }
        /* devices, fifos and sockets are never in forest's image: skipped */
    }
    if (err != SQFS_OK)
        rc = -1;
    sqfs_traverse_close(&trv);
    sqfs_destroy(&fs);
    close(dfd);
    if (chdir("/") != 0)
        rc = -1;
    return rc;
}

static int rm_one(const char *p, const struct stat *st, int flag, struct FTW *f) {
    (void)st; (void)f;
    if (flag == FTW_DP)
        return rmdir(p);
    return unlink(p);
}

static void rm_tree(const char *dir) {
    nftw(dir, rm_one, 32, FTW_DEPTH | FTW_PHYS | FTW_MOUNT);
}

/* ------------------------------------------------------------ running */
static void set_env(const char *appdir, const char *image, const char *argv0, const char *owd) {
    setenv("APPDIR", appdir, 1);
    setenv("APPIMAGE", image, 1);
    setenv("ARGV0", argv0, 1);
    if (owd)
        setenv("OWD", owd, 1);
}

static void exec_apprun(const char *appdir, char **argv) {
    char path[PATH_MAX];
    snprintf(path, sizeof path, "%s/AppRun", appdir);
    argv[0] = path;
    execv(path, argv);
    die("could not start AppRun");
}

static const char *tmp_base(void) {
    const char *t = getenv("TMPDIR");
    return (t && t[0] == '/') ? t : "/tmp";
}

static pid_t child_pid;
static void forward(int sig) {
    if (child_pid > 0)
        kill(child_pid, sig);
}

static int extract_and_run(const char *image, off_t offset, char **argv, const char *owd) {
    char dir[PATH_MAX];
    snprintf(dir, sizeof dir, "%s/.forest-run.XXXXXX", tmp_base());
    if (!mkdtemp(dir))
        die("could not make a folder in $TMPDIR to unpack into");
    if (extract(image, offset, dir) != 0) {
        rm_tree(dir);
        die("could not unpack the AppImage");
    }
    set_env(dir, image, argv[0], owd);
    child_pid = fork();
    if (child_pid < 0) {
        rm_tree(dir);
        die("fork failed");
    }
    if (child_pid == 0)
        exec_apprun(dir, argv);
    signal(SIGINT, forward);
    signal(SIGTERM, forward);
    signal(SIGHUP, forward);
    int status = 0;
    while (waitpid(child_pid, &status, 0) < 0 && errno == EINTR)
        ;
    rm_tree(dir);
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}

/* ------------------------------------------------------------ FUSE mount */
struct server {
    sqfs_ll_chan ch;
    const char *mountpoint;
    int keepalive;
};

/* Ends the FUSE loop once forest and everything that kept the pipe open
 * have exited: the lazy unmount makes the kernel end the session. */
static void *watch_keepalive(void *arg) {
    struct server *s = arg;
    char c;
    ssize_t n;
    while ((n = read(s->keepalive, &c, 1)) > 0 || (n < 0 && errno == EINTR))
        ;
    fuse_session_exit(s->ch.session);
    fuse_session_unmount(s->ch.session);
    return NULL;
}

static int serve(const char *image, off_t offset, const char *mountpoint, int ready, int keepalive) {
    signal(SIGINT, SIG_IGN);
    signal(SIGTERM, SIG_IGN);
    signal(SIGHUP, SIG_IGN);
    if (chdir("/") != 0)
        return 1;
    sqfs_ll *ll = sqfs_ll_open(image, (size_t)offset);
    if (!ll)
        return 1;
    struct fuse_lowlevel_ops ops;
    memset(&ops, 0, sizeof ops);
    ops.init = sqfs_ll_op_init;
    ops.getattr = sqfs_ll_op_getattr;
    ops.opendir = sqfs_ll_op_opendir;
    ops.releasedir = sqfs_ll_op_releasedir;
    ops.readdir = sqfs_ll_op_readdir;
    ops.lookup = sqfs_ll_op_lookup;
    ops.open = sqfs_ll_op_open;
    ops.create = sqfs_ll_op_create;
    ops.release = sqfs_ll_op_release;
    ops.read = sqfs_ll_op_read;
    ops.readlink = sqfs_ll_op_readlink;
    ops.listxattr = sqfs_ll_op_listxattr;
    ops.getxattr = sqfs_ll_op_getxattr;
    ops.forget = sqfs_ll_op_forget;

    char *fargv[] = {"forest", "-o", "ro,nodev,nosuid,fsname=forest,subtype=forest", NULL};
    struct fuse_args args = FUSE_ARGS_INIT(3, fargv);
    struct server s = {.mountpoint = mountpoint, .keepalive = keepalive};
    /* fusermount3's own complaints (no /dev/fuse ...) are noise here: the
     * fallback below says what happens instead. */
    int saved = dup(2), null = open("/dev/null", O_WRONLY | O_CLOEXEC);
    if (null >= 0)
        dup2(null, 2);
    sqfs_err err = sqfs_ll_mount(&s.ch, mountpoint, &args, &ops, sizeof ops, ll);
    if (saved >= 0)
        dup2(saved, 2);
    if (err != SQFS_OK)
        return 1;
    if (write(ready, "y", 1) != 1)
        return 1;
    close(ready);
    pthread_t t;
    pthread_create(&t, NULL, watch_keepalive, &s);
    fuse_session_loop(s.ch.session);
    pthread_join(t, NULL);
    fuse_session_destroy(s.ch.session);
    rmdir(mountpoint);
    return 0;
}

static int mount_and_run(const char *image, off_t offset, char **argv, const char *owd) {
    char mnt[PATH_MAX];
    snprintf(mnt, sizeof mnt, "%s/.mount_forest.XXXXXX", tmp_base());
    if (!mkdtemp(mnt))
        return -1;
    int ready[2], keep[2];
    if (pipe2(ready, O_CLOEXEC) != 0 || pipe(keep) != 0) {
        rmdir(mnt);
        return -1;
    }
    pid_t pid = fork();
    if (pid < 0) {
        rmdir(mnt);
        return -1;
    }
    if (pid == 0) {
        close(ready[0]);
        close(keep[1]);
        setsid();
        _exit(serve(image, offset, mnt, ready[1], keep[0]));
    }
    close(ready[1]);
    close(keep[0]);
    char c = 0;
    ssize_t n;
    while ((n = read(ready[0], &c, 1)) < 0 && errno == EINTR)
        ;
    close(ready[0]);
    if (n != 1) {
        close(keep[1]);
        waitpid(pid, NULL, 0);
        rmdir(mnt);
        return -1;
    }
    /* keep[1] stays open (no close-on-exec) in forest and what it starts */
    set_env(mnt, image, argv[0], owd);
    exec_apprun(mnt, argv);
    return -1;
}

/* ------------------------------------------------------------ main */
int main(int argc, char **argv) {
    char image[PATH_MAX];
    ssize_t n = readlink("/proc/self/exe", image, sizeof image - 1);
    if (n <= 0)
        die("cannot find its own file (/proc/self/exe)");
    image[n] = '\0';
    off_t offset = elf_size(image);
    if (offset <= 0)
        die("this file has no app image in it (damaged download?)");
    char owd_buf[PATH_MAX];
    const char *owd = getcwd(owd_buf, sizeof owd_buf);

    if (argc > 1 && strncmp(argv[1], "--appimage-", 11) == 0) {
        const char *opt = argv[1] + 11;
        if (strcmp(opt, "offset") == 0) {
            printf("%lld\n", (long long)offset);
            return 0;
        }
        if (strcmp(opt, "version") == 0) {
            puts(RUNTIME_VERSION);
            return 0;
        }
        if (strcmp(opt, "extract") == 0) {
            if (mkdir("squashfs-root", 0755) != 0)
                die("./squashfs-root already exists or cannot be made");
            if (extract(image, offset, "squashfs-root") != 0)
                die("could not unpack into ./squashfs-root");
            if (owd && chdir(owd) != 0)
                return 1;
            puts("squashfs-root");
            return 0;
        }
        if (strcmp(opt, "extract-and-run") == 0)
            return extract_and_run(image, offset, argv + 1, owd);
        if (strcmp(opt, "help") != 0)
            fprintf(stderr, "unknown option %s\n", argv[1]);
        puts("--appimage-extract  --appimage-extract-and-run  --appimage-offset  "
             "--appimage-version  --appimage-help");
        return strcmp(opt, "help") == 0 ? 0 : 2;
    }

    const char *ear = getenv("APPIMAGE_EXTRACT_AND_RUN");
    if (!(ear && strcmp(ear, "1") == 0)) {
        mount_and_run(image, offset, argv, owd);
        fprintf(stderr, "forest: FUSE is not available here, so the app is unpacked into $TMPDIR "
                        "for this run (slower start).  Installing fuse3 avoids this.\n");
    }
    return extract_and_run(image, offset, argv, owd);
}
