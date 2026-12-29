#include <time.h>

time_t time(time_t *result) {
    /* No wall clock is available. Use a reproducible Unix epoch. */
    if (result) *result = 0;
    return 0;
}

static int leap_year(int year) {
    return year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
}

struct tm *localtime(const time_t *timestamp) {
    static const int month_days[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    static struct tm result;
    long day = *timestamp / 86400L;
    long second = *timestamp % 86400L;
    int year = 1970;
    int days_in_year, days_in_month;

    if (second < 0) {
        second += 86400L;
        --day;
    }
    result.tm_wday = (int)((day + 4) % 7);
    if (result.tm_wday < 0) result.tm_wday += 7;
    while (day < 0) {
        --year;
        day += 365 + leap_year(year);
    }
    days_in_year = 365 + leap_year(year);
    while (day >= days_in_year) {
        day -= days_in_year;
        ++year;
        days_in_year = 365 + leap_year(year);
    }
    result.tm_year = year - 1900;
    result.tm_yday = (int)day;
    result.tm_mon = 0;
    days_in_month = month_days[0];
    while (day >= days_in_month) {
        day -= days_in_month;
        ++result.tm_mon;
        days_in_month = month_days[result.tm_mon];
        if (result.tm_mon == 1) days_in_month += leap_year(year);
    }
    result.tm_mday = (int)day + 1;
    result.tm_hour = (int)(second / 3600);
    result.tm_min = (int)(second / 60 % 60);
    result.tm_sec = (int)(second % 60);
    result.tm_isdst = 0;
    return &result;
}
