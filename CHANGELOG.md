# Changelog

## Unreleased

### Fixed

- Historical consumption and generation periods are now correct on DST days
  ([#58](https://github.com/ldotlopez/ideenergy/issues/58)). Before, hours were
  counted as if every day had 24 hours: on the autumn day (25 hourly values) the
  repeated 02:00 hour was lost and later values were shifted one hour; on the
  spring day (23 values) a non-existent 02:00 hour was produced. Multi-day ranges
  that included a DST day were shifted for every following day.

### Notes

- The API is unchanged: periods are still naive datetimes in Spanish local time
  (Europe/Madrid). On the autumn DST day the repeated hour is returned as `02:00`
  with `fold=1`. To get the exact instant, attach the zone with
  `dt.replace(tzinfo=ZoneInfo("Europe/Madrid"))`.
- Naive comparisons ignore `fold`: both autumn `02:00` periods compare and hash
  equal, so do not key or deduplicate periods by the bare datetime. Naive
  `end - start` is also not one hour on DST days.
- Timezone-aware datetimes are planned for the next major release, in
  coordination with the Home Assistant integration
  ([#74](https://github.com/ldotlopez/ideenergy/issues/74)).
