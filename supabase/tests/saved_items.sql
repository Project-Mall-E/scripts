-- Run by saved_items.sh after the migration. Any failed check stops psql.
-- ann is ...001 and bob is ...002.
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
create function affected(statement text) returns bigint language plpgsql as $$
declare n bigint;
begin
  execute statement;
  get diagnostics n = row_count;
  return n;
end $$;

set role authenticated;
set request.uid = '00000000-0000-0000-0000-000000000001';

-- A user adds, reads, changes and removes their own items. user_id comes from the session.
insert into product_favorites (item_link, item_name, item_image_link, store, price_text)
  values ('https://shop/ann-shirt', 'Ann Shirt', 'https://img/1', 'AE', '$30'),
         ('https://shop/ann-hat', 'Ann Hat', null, 'Gap', null);
insert into lists (id, name) values ('10000000-0000-0000-0000-000000000001', 'Ann summer');
insert into list_items (list_id, item_link, item_name, store)
  values ('10000000-0000-0000-0000-000000000001', 'https://shop/ann-shirt', 'Ann Shirt', 'AE');
insert into store_favorites (user_id, store_name) values (auth.uid(), 'AmericanEagle');
do $$ begin
  assert (select count(*) = 2 and bool_and(user_id = auth.uid()) from product_favorites), 'own favorites';
  assert affected($q$update product_favorites set price_text = '$25' where item_link = 'https://shop/ann-shirt'$q$) = 1, 'change favorite';
  assert affected($q$update lists set name = 'Ann winter'$q$) = 1, 'rename list';
  assert affected($q$update list_items set item_name = 'Ann Linen Shirt'$q$) = 1, 'change item';
  assert affected($q$delete from product_favorites where item_link = 'https://shop/ann-hat'$q$) = 1, 'remove favorite';
end $$;

-- One product is in the favorites, or in one list, only once.
select expect_error($q$insert into product_favorites (item_link, item_name, store) values ('https://shop/ann-shirt', 'Again', 'AE')$q$, '23505');
select expect_error($q$insert into list_items (list_id, item_link, item_name, store) values ('10000000-0000-0000-0000-000000000001', 'https://shop/ann-shirt', 'Again', 'AE')$q$, '23505');

-- A saved item does not need the product in the catalog, and stays when the product goes.
reset role;
insert into products (store, item_name, item_link) values ('AE', 'Ann Shirt', 'https://shop/ann-shirt');
delete from products where item_link = 'https://shop/ann-shirt';
do $$ begin
  assert (select count(*) = 1 from product_favorites where item_name = 'Ann Shirt'), 'favorite kept';
  assert (select count(*) = 1 from list_items where item_link = 'https://shop/ann-shirt'), 'list item kept';
end $$;

-- Bad values.
set role authenticated;
select expect_error(bad, '23514') from unnest(array[
  $q$insert into lists (name) values ('   ')$q$,
  $q$insert into lists (name) values (repeat('n', 101))$q$,
  $q$insert into product_favorites (item_link, item_name, store) values ('', 'x', 'AE')$q$,
  $q$insert into product_favorites (item_link, item_name, store) values (repeat('l', 1025), 'x', 'AE')$q$,
  $q$insert into product_favorites (item_link, item_name, store) values ('https://shop/long', repeat('n', 301), 'AE')$q$,
  $q$insert into list_items (list_id, item_link, item_name, store, item_image_link) values ('10000000-0000-0000-0000-000000000001', 'https://shop/img', 'x', 'AE', repeat('i', 1025))$q$
]) as bad;

-- Another user reads and changes nothing of ann, and adds nothing to her list or in her name.
set request.uid = '00000000-0000-0000-0000-000000000002';
insert into lists (id, name) values ('10000000-0000-0000-0000-000000000002', 'Bob list');
do $$ begin
  assert (select count(*) = 0 from product_favorites), 'read favorites of another user';
  assert (select count(*) = 1 and min(name) = 'Bob list' from lists), 'read lists of another user';
  assert (select count(*) = 0 from list_items), 'read items of another user';
  assert affected($q$update product_favorites set item_name = 'bob was here'$q$) = 0, 'update favorite';
  assert affected($q$update lists set name = 'bob was here' where id = '10000000-0000-0000-0000-000000000001'$q$) = 0, 'update list';
  assert affected($q$update list_items set item_name = 'bob was here'$q$) = 0, 'update item';
  assert affected($q$delete from product_favorites$q$) = 0, 'delete favorite';
  assert affected($q$delete from list_items$q$) = 0, 'delete item';
  assert affected($q$delete from lists where id = '10000000-0000-0000-0000-000000000001'$q$) = 0, 'delete list';
end $$;
select expect_error(bad, '42501') from unnest(array[
  $q$insert into product_favorites (user_id, item_link, item_name, store) values ('00000000-0000-0000-0000-000000000001', 'https://shop/bob', 'x', 'AE')$q$,
  $q$insert into lists (user_id, name) values ('00000000-0000-0000-0000-000000000001', 'for ann')$q$,
  $q$insert into list_items (list_id, item_link, item_name, store) values ('10000000-0000-0000-0000-000000000001', 'https://shop/bob', 'x', 'AE')$q$,
  $q$update lists set user_id = '00000000-0000-0000-0000-000000000001'$q$
]) as bad;
insert into list_items (list_id, item_link, item_name, store)
  values ('10000000-0000-0000-0000-000000000002', 'https://shop/bob-cap', 'Bob Cap', 'On');
select expect_error($q$update list_items set list_id = '10000000-0000-0000-0000-000000000001'$q$, '42501');

-- Anonymous users have no access.
reset role;
set role anon;
reset request.uid;
select expect_error(format(statement, t), '42501')
from unnest(array['product_favorites', 'lists', 'list_items']) as t,
  unnest(array['select * from %I', 'delete from %I', 'insert into %I default values',
    'update %I set created_at = now()']) as statement;

-- Limits, for each account on its own. Bob fills up; ann can still save.
reset role;
set role authenticated;
set request.uid = '00000000-0000-0000-0000-000000000002';
insert into product_favorites (item_link, item_name, store)
  select 'https://shop/f' || n, 'f', 'AE' from generate_series(1, 1000) n;
select expect_error($q$insert into product_favorites (item_link, item_name, store) values ('https://shop/f1001', 'f', 'AE')$q$, '23514');
-- A repeated save that adds nothing is not refused at the limit.
insert into product_favorites (item_link, item_name, store) values ('https://shop/f1', 'f', 'AE')
  on conflict do nothing;
insert into lists (name) select 'l' || n from generate_series(1, 99) n;
select expect_error($q$insert into lists (name) values ('one too many')$q$, '23514');
-- 2000 items over all lists: 1 is there, add 1999 to a second list.
insert into list_items (list_id, item_link, item_name, store)
  select (select id from lists where name = 'l1'), 'https://shop/i' || n, 'i', 'AE' from generate_series(1, 1999) n;
select expect_error($q$insert into list_items (list_id, item_link, item_name, store) values ('10000000-0000-0000-0000-000000000002', 'https://shop/i2001', 'i', 'AE')$q$, '23514');
set request.uid = '00000000-0000-0000-0000-000000000001';
insert into product_favorites (item_link, item_name, store) values ('https://shop/ann-bag', 'Ann Bag', 'AE');
insert into lists (name) values ('Ann second');

-- Removing a list removes its items.
do $$ begin
  assert affected($q$delete from lists where id = '10000000-0000-0000-0000-000000000001'$q$) = 1, 'delete own list';
  assert (select count(*) = 0 from list_items), 'items of the list';
end $$;
insert into lists (id, name) values ('10000000-0000-0000-0000-000000000003', 'Ann third');
insert into list_items (list_id, item_link, item_name, store)
  values ('10000000-0000-0000-0000-000000000003', 'https://shop/ann-bag', 'Ann Bag', 'AE');

-- A deleted account loses its saved items; the other account keeps them.
reset role;
delete from auth.users where id = '00000000-0000-0000-0000-000000000002';
do $$ begin
  assert (select count(*) = 2 from product_favorites), 'favorites after account deletion';
  assert (select count(*) = 2 from lists), 'lists after account deletion';
  assert (select count(*) = 1 from list_items), 'items after account deletion';
end $$;
delete from auth.users where id = '00000000-0000-0000-0000-000000000001';
do $$ begin
  assert (select count(*) = 0 from product_favorites) and (select count(*) = 0 from lists)
    and (select count(*) = 0 from list_items), 'nothing left';
end $$;
