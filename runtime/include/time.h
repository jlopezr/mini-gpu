#ifndef MINI_TIME_H
#define MINI_TIME_H

/* MiniISA uses signed 32-bit seconds since the Unix epoch. */
typedef long time_t;

struct tm {
    int tm_sec;
    int tm_min;
    int tm_hour;
    int tm_mday;
    int tm_mon;
    int tm_year;
    int tm_wday;
    int tm_yday;
    int tm_isdst;
};

time_t time(time_t *result);
struct tm *localtime(const time_t *timestamp);

#endif
