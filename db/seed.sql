-- Pennywhistle Sewing, a fictional shop with a repair bench. Every person, machine, brand, carrier
-- and number below is invented. The shop's "today" is Tuesday 2027-01-12.
delete from shop.workspaces where id = shop.template_workspace();

insert into shop.workspaces (id, business_date, expires_at)
values (shop.template_workspace(), '2027-01-12', 'infinity');

insert into shop.customers (workspace_id, id, name, email, city)
select shop.template_workspace(), v.* from (values
  (1, 'Dana Whitlock',   'dana@whitlock.example.com',   'Asheville'),
  (2, 'Priya Raman',     'priya@raman.example.com',     'Tucson'),
  (3, 'Marcus Oyelaran', 'marcus@oyelaran.example.com', 'Duluth'),
  (4, 'Elena Sorvino',   'elena@sorvino.example.com',   'Spokane'),
  (5, 'Tom Ashby',       'tom@ashby.example.com',       'Boise'),
  (6, 'Grace Lindqvist', 'grace@lindqvist.example.com', 'Madison')
) v;

insert into shop.products (workspace_id, sku, name, kind, price_cents, stock, final_sale)
select shop.template_workspace(), v.* from (values
  ('WF-210',  'Wrenfield 210 mechanical sewing machine',      'machine',   24900, 4, false),
  ('WF-450',  'Wrenfield 450 computerized sewing machine',    'machine',   68900, 2, false),
  ('WF-90',   'Wrenfield 90 travel sewing machine',           'machine',   15900, 0, false),
  ('QL-Q7',   'Quillon Q7 overlock machine',                  'machine',   42900, 3, false),
  ('QL-Q900', 'Quillon Q900 long-arm quilting machine',       'machine',  189000, 1, false),
  ('FT-WALK', 'Walking foot for Wrenfield 200 and 400',       'accessory',  8400, 6, false),
  ('FT-BTNH', 'Buttonhole foot, one step',                    'accessory',  3600, 5, false),
  ('FT-BTN4', 'Buttonhole foot, four step',                   'accessory',  3600, 3, false),
  ('FT-ZIP',  'Zipper foot',                                  'accessory',  1800, 9, false),
  ('FT-ROLL', 'Rolled hem foot set',                          'accessory',  4200, 0, false),
  ('TB-EXT',  'Extension table for Wrenfield 200 and 400',    'accessory',  9500, 2, false),
  ('CS-HARD', 'Hard carrying case',                           'accessory',  6800, 4, false),
  ('PD-Q7',   'Foot pedal for Quillon Q7',                    'part',       6400, 2, false),
  ('BC-WF',   'Bobbin case for Wrenfield 200 and 400',        'part',       3800, 7, false),
  ('TN-450',  'Tension assembly for Wrenfield 450',           'part',       5800, 1, false),
  ('LED-WF',  'LED lamp for Wrenfield 200 and 400',           'part',       1400, 8, false),
  ('BLT-210', 'Motor belt for Wrenfield 210',                 'part',       2200, 5, true),
  ('ND-90',   'Universal needles 90/14, pack of 10',          'part',        750, 40, true),
  ('BB-15',   'Class 15 bobbins, pack of 10',                 'part',        600, 25, true),
  ('FB-LIN',  'Linen, cut to length, per yard',               'accessory',  1900, 60, true)
) v;

insert into shop.orders (workspace_id, id, customer_id, status, placed_on, delivered_on, carrier, tracking)
select shop.template_workspace(), v.id, v.c, v.s, v.p::date, v.d::date, v.carrier, v.tracking from (values
  (1017, 3, 'delivered',  '2026-12-07', '2026-12-12', 'Tumbleweft Parcel', 'TW48201177'),
  (1018, 3, 'delivered',  '2026-12-08', '2026-12-13', 'Tumbleweft Parcel', 'TW48201964'),
  (1027, 5, 'delivered',  '2026-12-15', '2026-12-20', 'Tumbleweft Parcel', 'TW48207310'),
  (1029, 6, 'delivered',  '2026-12-17', '2026-12-22', 'Tumbleweft Parcel', 'TW48208845'),
  (1031, 2, 'shipped',    '2027-01-07', null,         'Tumbleweft Parcel', 'TW48213077'),
  (1035, 4, 'delivered',  '2026-12-30', '2027-01-04', 'Tumbleweft Parcel', 'TW48212230'),
  (1036, 4, 'cancelled',  '2026-12-31', null,         null,               null),
  (1039, 2, 'delivered',  '2026-12-28', '2027-01-02', 'Tumbleweft Parcel', 'TW48211590'),
  (1040, 5, 'delivered',  '2027-01-03', '2027-01-07', 'Tumbleweft Parcel', 'TW48212908'),
  (1042, 1, 'delivered',  '2026-12-23', '2026-12-29', 'Tumbleweft Parcel', 'TW48210466'),
  (1043, 1, 'processing', '2027-01-10', null,         null,               null),
  (1044, 6, 'shipped',    '2027-01-09', null,         'Tumbleweft Parcel', 'TW48213822')
) v (id, c, s, p, d, carrier, tracking);

insert into shop.order_lines (workspace_id, order_id, line_no, customer_id, sku, qty, unit_cents)
select shop.template_workspace(), v.o, v.l, v.c, v.sku, v.q, p.price_cents from (values
  (1017, 1, 3, 'PD-Q7',   1),
  (1018, 1, 3, 'FT-ROLL', 1),
  (1027, 1, 5, 'QL-Q7',   1),
  (1029, 1, 6, 'WF-210',  1),
  (1029, 2, 6, 'CS-HARD', 1),
  (1031, 1, 2, 'BC-WF',   1),
  (1035, 1, 4, 'FT-BTNH', 1),
  (1036, 1, 4, 'WF-90',   1),
  (1039, 1, 2, 'WF-450',  1),
  (1040, 1, 5, 'BLT-210', 2),
  (1042, 1, 1, 'FT-WALK', 1),
  (1042, 2, 1, 'ND-90',   2),
  (1043, 1, 1, 'TB-EXT',  1),
  (1044, 1, 6, 'LED-WF',  2)
) v (o, l, c, sku, q)
join shop.products p on p.workspace_id = shop.template_workspace() and p.sku = v.sku;

-- The bench works Tuesday to Saturday, four drop-offs a day, for the next two weeks. Every third
-- slot is already taken by a walk-in.
insert into shop.service_slots (workspace_id, id, day, start_time, taken)
select shop.template_workspace(), n, day, start_time, n % 3 = 1
from (
  select row_number() over (order by d, t)::int as n, d::date as day, t as start_time
  from generate_series('2027-01-13'::date, '2027-01-23'::date, interval '1 day') d,
       unnest(array['09:00', '11:00', '14:00', '16:00']::time[]) t
  where extract(isodow from d) between 2 and 6
) s;

insert into shop.counters (workspace_id, name, value) values
  (shop.template_workspace(), 'action', 5000),
  (shop.template_workspace(), 'booking', 3000),
  (shop.template_workspace(), 'sale', 7000),
  (shop.template_workspace(), 'message', 0),
  (shop.template_workspace(), 'conversation', 0),
  (shop.template_workspace(), 'answer', 0);
