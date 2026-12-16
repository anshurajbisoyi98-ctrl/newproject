"""The memo's fixed numbers. Each one is printed in the memo as an assumption."""
from fractions import Fraction

CONFIDENCE = 0.90             # worst case: the 90% quantile of the loss rate, given what has settled
MIN_SETTLED = 20              # settled orders an ad set needs before it can take full funding
TEST_SHARE = Fraction(1, 10)  # of the budget, shared by every ad set still being tested
MIN_MATCHED = Fraction(3, 5)  # orders found for an ad set, against the results Meta reports for it
SETTLE_DAYS = 10              # days from order to a final status, when the file can't tell us
SETTLE_SAMPLE = 5             # settled orders with both dates needed before the file can tell us
SLOWER_DAYS = 1               # when losses take longer than this past good results, on average, judge older orders too
NEXT_FILE_DAYS = 7            # check date when the fix is a better file, not more time
