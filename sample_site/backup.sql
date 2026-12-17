-- 한빛영어학원 회원 DB 백업 (샘플: 링크 없이 /backup.sql 주소로만 열리는 파일)
CREATE TABLE members (id INT, name VARCHAR(20), jumin CHAR(14), phone VARCHAR(13));
INSERT INTO members (id, name, jumin, phone) VALUES (1, '오세윤', '850412-1234560', '010-3030-4040');
INSERT INTO members (id, name, jumin, phone) VALUES (2, '배수아', '880303-1123457', '010-7070-8080');
