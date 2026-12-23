-- How each price was worked out, so the job card can show it: the trip's driving
-- distance, the miles it was billed for, each line of the price, when the driver comes
-- and the route's line for the map (deleted with the job, see src/towdemo/cleanup.py), as
-- JSON (see `PriceBreakdown` in models.py). A price can't be worked out again
-- later: Google's miles and the night and weekend extra depend on when it was asked.
-- Saved with each price and copied to the job with the price, like `priced_trip`.
-- Empty for prices saved before this was added.
ALTER TABLE quotes ADD COLUMN breakdown TEXT;
ALTER TABLE jobs ADD COLUMN breakdown TEXT;
