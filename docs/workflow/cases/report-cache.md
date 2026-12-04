# Weekly report requests

A developer suspects repeated requests for the same report read the database twice. What explains the difference
between the two runs below? How frequently do production users pay for an extra read?

These fixture results come from two runs of the same application build, each starting with an empty cache and the
same database contents. In each run the client requests the same report twice before anything expires. The sole
configuration change between runs is whether the report cache is enabled.

| Run | Cache | Database reads after first request | Cumulative reads after second request | Returned reports |
| --- | --- | ---: | ---: | --- |
| A | disabled | 1 | 2 | identical |
| B | enabled | 1 | 1 | identical |
