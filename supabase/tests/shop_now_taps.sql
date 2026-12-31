-- Run by shop_now_taps.sh after the migration. Any failed check stops psql.
create function expect_error(statement text, expected text) returns void language plpgsql as $$
begin
  begin
    execute statement;
  exception when others then
    if sqlstate = expected then return; end if;
    raise;
  end;
  raise exception 'accepted: %', statement;
end $$;

insert into products (store, item_name, item_link) values
  ('AmericanEagle', 'Shirt', 'https://shop/shirt'),
  ('Gap', 'Hat', 'https://shop/hat'),
  ('Uniqlo', 'Cap', 'https://shop/cap');

-- The day is the UTC day, also when the session has another time zone. One of these two zones has
-- another date than UTC at any time of the day.
set timezone = 'Pacific/Kiritimati';
set role anon;
select count_shop_now_tap('https://shop/shirt');
set timezone = 'Etc/GMT+12';
select count_shop_now_tap('https://shop/shirt');
reset role;
set role authenticated;
set request.uid = '00000000-0000-0000-0000-000000000001';
select count_shop_now_tap('https://shop/shirt');
select count_shop_now_tap('https://shop/hat');
-- A link that is not in the catalog is ignored without an error.
select count_shop_now_tap('https://shop/unknown');
select count_shop_now_tap('');
select count_shop_now_tap(null);
reset role;
reset timezone;
do $$ begin
  assert (select count(*) = 2 from shop_now_taps), 'one row for each day and product';
  assert (select taps = 3 and store = 'AmericanEagle' and day = (now() at time zone 'utc')::date
    from shop_now_taps where item_link = 'https://shop/shirt'), 'shirt';
  assert (select taps = 1 and store = 'Gap' from shop_now_taps where item_link = 'https://shop/hat'), 'hat';
end $$;

-- Signed-in and signed-out callers cannot read, add, change or delete the counts.
set role anon;
select expect_error(statement, '42501') from unnest(array[
  'select * from shop_now_taps',
  $q$insert into shop_now_taps (day, item_link, store) values (current_date, 'x', 'y')$q$,
  'update shop_now_taps set taps = 100',
  'delete from shop_now_taps',
  'truncate shop_now_taps'
]) as statement;
reset role;
set role authenticated;
select expect_error(statement, '42501') from unnest(array[
  'select * from shop_now_taps',
  $q$insert into shop_now_taps (day, item_link, store) values (current_date, 'x', 'y')$q$,
  'update shop_now_taps set taps = 100',
  'delete from shop_now_taps',
  'truncate shop_now_taps'
]) as statement;
reset role;

-- The table holds these columns and no other: no user id, device id or IP address.
do $$ begin
  assert (select array_agg(column_name::text order by ordinal_position) = array['day', 'item_link', 'store', 'taps']
    from information_schema.columns where table_schema = 'public' and table_name = 'shop_now_taps'), 'columns';
end $$;

-- A count stays when its product leaves the catalog, and the old link then adds nothing.
delete from products where item_link = 'https://shop/shirt';
select count_shop_now_tap('https://shop/shirt');
do $$ begin
  assert (select taps = 3 from shop_now_taps where item_link = 'https://shop/shirt'), 'count kept';
end $$;

-- Taps for each store and month: the query of ../README.md.
insert into shop_now_taps (day, item_link, store, taps) values
  ('2025-01-01', 'https://shop/a', 'Gap', 5),
  ('2025-01-31', 'https://shop/b', 'Gap', 7),
  ('2025-02-01', 'https://shop/a', 'Gap', 11),
  ('2025-01-15', 'https://shop/c', 'Uniqlo', 13);
create temp view monthly as
select date_trunc('month', day)::date as month, store, sum(taps) as taps
from public.shop_now_taps
group by 1, 2
order by 1, 2;
do $$ begin
  assert (select array_agg(format('%s %s %s', month, store, taps) order by month, store)
      = array['2025-01-01 Gap 12', '2025-01-01 Uniqlo 13', '2025-02-01 Gap 11']
    from monthly where month < '2025-03-01'), 'taps for each store and month';
end $$;
