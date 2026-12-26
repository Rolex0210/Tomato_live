BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS actors(
 id TEXT PRIMARY KEY, role TEXT NOT NULL CHECK(role IN ('customer','restaurant','rider','admin')),
 capacity INTEGER NOT NULL CHECK(capacity BETWEEN 1 AND 20), lat REAL, lng REAL
);
CREATE TABLE IF NOT EXISTS locations(
 k INTEGER PRIMARY KEY, rider TEXT NOT NULL UNIQUE REFERENCES actors, lat REAL NOT NULL CHECK(abs(lat)<=90),
 lng REAL NOT NULL CHECK(abs(lng)<=180), seen REAL NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS geo USING rtree(k, south,north,west,east);
CREATE TRIGGER IF NOT EXISTS first_ping AFTER INSERT ON locations BEGIN
 INSERT INTO geo VALUES(new.rowid,new.lat,new.lat,new.lng,new.lng);
END;
CREATE TRIGGER IF NOT EXISTS move AFTER UPDATE ON locations BEGIN
 UPDATE geo SET south=new.lat,north=new.lat,west=new.lng,east=new.lng WHERE k=new.rowid;
END;
CREATE TRIGGER IF NOT EXISTS remove_ping AFTER DELETE ON locations BEGIN
 DELETE FROM geo WHERE k=old.rowid;
END;
CREATE TABLE IF NOT EXISTS orders(
 id TEXT PRIMARY KEY, customer TEXT NOT NULL REFERENCES actors, restaurant TEXT NOT NULL REFERENCES actors,
 idem TEXT NOT NULL, payload TEXT NOT NULL, cents INTEGER NOT NULL CHECK(cents>0),
 lat REAL NOT NULL, lng REAL NOT NULL, created REAL NOT NULL,
 status TEXT NOT NULL DEFAULT 'PLACED' CHECK(status IN ('PLACED','ACCEPTED','READY','PICKED_UP','DELIVERED','CANCELLED')),
 paid INTEGER NOT NULL DEFAULT 0 CHECK(paid IN (0,1)),
 rider TEXT REFERENCES actors, UNIQUE(customer,idem),
 CHECK(status IN ('PLACED','CANCELLED') OR paid=1),
 CHECK(status NOT IN ('PICKED_UP','DELIVERED') OR rider IS NOT NULL),
 CHECK(rider IS NULL OR status IN ('READY','PICKED_UP','DELIVERED'))
);
CREATE INDEX IF NOT EXISTS workload ON orders(rider,status);
CREATE TABLE IF NOT EXISTS payments(id TEXT PRIMARY KEY, order_id TEXT UNIQUE NOT NULL REFERENCES orders);
CREATE TABLE IF NOT EXISTS jobs(order_id TEXT PRIMARY KEY REFERENCES orders, due REAL NOT NULL);
CREATE INDEX IF NOT EXISTS due_jobs ON jobs(due);
CREATE TABLE IF NOT EXISTS offers(
 id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders, rider TEXT NOT NULL REFERENCES actors,
 expires REAL NOT NULL, state TEXT NOT NULL CHECK(state IN ('open','expired','taken','void'))
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open ON offers(order_id) WHERE state='open';
CREATE UNIQUE INDEX IF NOT EXISTS one_taken ON offers(order_id) WHERE state='taken';
CREATE INDEX IF NOT EXISTS reserved ON offers(rider,state,expires);
CREATE INDEX IF NOT EXISTS history ON offers(order_id,expires);
CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders,
 status TEXT NOT NULL, rider TEXT, paid INTEGER NOT NULL, at_time REAL NOT NULL);
CREATE INDEX IF NOT EXISTS stream ON events(order_id,seq);
CREATE TRIGGER IF NOT EXISTS transitions BEFORE UPDATE OF status ON orders WHEN NOT (
 (old.status='PLACED' AND new.status='ACCEPTED') OR
 (old.status='ACCEPTED' AND new.status='READY') OR
 (old.status='READY' AND new.status='PICKED_UP') OR
 (old.status='PICKED_UP' AND new.status='DELIVERED') OR
 (old.status IN ('PLACED','ACCEPTED','READY') AND new.status='CANCELLED')
) BEGIN SELECT RAISE(ABORT,'illegal transition'); END;
CREATE TRIGGER IF NOT EXISTS keep_assignment BEFORE UPDATE OF rider ON orders
WHEN old.rider IS NOT NULL AND new.rider IS NULL AND new.status!='CANCELLED'
BEGIN SELECT RAISE(ABORT,'cannot release active assignment'); END;
CREATE TRIGGER IF NOT EXISTS guard BEFORE UPDATE OF rider ON orders WHEN new.rider IS NOT NULL BEGIN
 SELECT RAISE(ABORT,'invalid assignment') WHERE old.rider IS NOT NULL OR old.status!='READY'
 OR NOT EXISTS(SELECT 1 FROM actors WHERE id=new.rider AND role='rider')
 OR (SELECT count(*) FROM orders WHERE rider=new.rider AND status IN ('READY','PICKED_UP'))
 >= (SELECT capacity FROM actors WHERE id=new.rider);
END;
CREATE TRIGGER IF NOT EXISTS create_event AFTER INSERT ON orders BEGIN
 INSERT INTO events(order_id,status,rider,paid,at_time) VALUES(new.id,new.status,new.rider,new.paid,new.created);
END;
CREATE TRIGGER IF NOT EXISTS change_event AFTER UPDATE ON orders BEGIN
 INSERT INTO events(order_id,status,rider,paid,at_time) VALUES(new.id,new.status,new.rider,new.paid,unixepoch());
END;
CREATE TRIGGER IF NOT EXISTS enqueue AFTER UPDATE OF status ON orders WHEN new.status='READY' BEGIN
 INSERT INTO jobs VALUES(new.id,0);
END;
CREATE TRIGGER IF NOT EXISTS cleanup AFTER UPDATE ON orders WHEN new.status!='READY' OR new.rider IS NOT NULL BEGIN
 DELETE FROM jobs WHERE order_id=new.id;
 UPDATE offers SET state='void' WHERE order_id=new.id AND state='open';
END;
PRAGMA user_version=1;
COMMIT;
