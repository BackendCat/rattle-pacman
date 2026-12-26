/* Link to the public libalpm ABI. pacman rounds installed sizes for display. */
#define _POSIX_C_SOURCE 200809L
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>

extern int alpm_pkg_vercmp(const char *, const char *);
extern void *alpm_initialize(const char *, const char *, int *);
extern int alpm_release(void *);
extern void *alpm_register_syncdb(void *, const char *, int);
extern void *alpm_db_get_pkg(void *, const char *);
extern void *alpm_db_get_pkgcache(void *);
extern void *alpm_find_satisfier(void *, const char *);
extern off_t alpm_pkg_get_isize(void *);

int main(int argc, char **argv)
{
    void *handle = NULL, *db = NULL;
    if (argc == 4 || (argc == 5 && !strcmp(argv[4], "depends"))) {
        handle = alpm_initialize(argv[1], argv[2], NULL);
        if (!handle || !(db = alpm_register_syncdb(handle, argv[3], 0))) return 2;
    } else if (argc != 1) return 2;

    char *line = NULL;
    size_t capacity = 0;
    ssize_t length;
    while ((length = getline(&line, &capacity, stdin)) > 0) {
        if (line[length - 1] != '\n') return 2;
        line[length - 1] = '\0';
        if (argc == 5) {
            void *all = alpm_db_get_pkgcache(db);
            if (!all) return 2;
            puts(alpm_find_satisfier(all, line) ? "1" : "0");
        } else if (db) {
            void *pkg = alpm_db_get_pkg(db, line);
            if (!pkg) return 2;
            printf("%jd\n", (intmax_t)alpm_pkg_get_isize(pkg));
        } else {
            char *tab = strchr(line, '\t');
            if (!tab) return 2;
            *tab = '\0';
            int order = alpm_pkg_vercmp(line, tab + 1);
            printf("%d\n", (order > 0) - (order < 0));
        }
    }
    free(line);
    if (handle && alpm_release(handle)) return 2;
    return ferror(stdin) || fflush(stdout) == EOF;
}
