# L04 notes

1. The peak is **3.33 searches per second (200 a minute)**: 1,440 visitors × 20 searches = 28,800 searches a day, ÷ 86,400 seconds = 0.33 a second, × a peak factor of 10 = 3.33 a second.
2. The reservations must live in **PostgreSQL before the app can run as two instances**, because each instance would otherwise keep its own list: both could accept R7 for the same nights (even both as R101), while one shared database lets every instance see every booking.
3. The risk of caching the free-room search is a **stale result**: after Maya books R7, a cached search can still show R7 as free for up to 30 seconds. The rule that keeps bookings correct is that booking never reads the cache — it always checks PostgreSQL (and every booking raises the cache version).
