-- 批量更新投资风格标签
-- 根据频道描述和定位分类

-- 短线频道（超短、打板、龙头、游资）
UPDATE "Channel" SET "investmentStyle" = '短线' WHERE name = '复盘哥' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '短线' WHERE name = '橙子橙' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '短线' WHERE name = '小猎豹' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '短线' WHERE name = '大师兄' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '短线' WHERE name = '花月痕' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '短线' WHERE name = '潘凤' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '短线' WHERE name = '猫十三' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '短线' WHERE name = '大成路' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '短线' WHERE name = '杰哥进阶' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '短线' WHERE name = '苏三' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '短线' WHERE name = '金融小妖女' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '短线' WHERE name = '老多' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '短线' WHERE name = '姆爷的守护' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '短线' WHERE name = '丸子' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '短线' WHERE name = '主升战神' AND "isActive" = true;

-- 中长线频道（机构、价值投资、产业研究）
UPDATE "Channel" SET "investmentStyle" = '中长线' WHERE name = '私募机构圈' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '中长线' WHERE name = '格兰投研' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '中长线' WHERE name = '震哥' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '中长线' WHERE name = '洪灏' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '中长线' WHERE name = '小A滚雪球' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '中长线' WHERE name = '傅里叶的猫' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '中长线' WHERE name = '春秋研究院' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '中长线' WHERE name = '格知研究' AND "isActive" = true;

-- 盘面分析频道
UPDATE "Channel" SET "investmentStyle" = '盘面分析' WHERE name = '李梦尘' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '盘面分析' WHERE name = '李一恩' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '盘面分析' WHERE name = '舒九的小酒馆' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '盘面分析' WHERE name = '冷眼局中人' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '盘面分析' WHERE name = '时冲' AND "isActive" = true;

-- 题材/热点频道
UPDATE "Channel" SET "investmentStyle" = '题材' WHERE name = '投星资产' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '题材' WHERE name = '壹鹮' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '题材' WHERE name = '鲤多多' AND "isActive" = true;

-- 综合/学习频道
UPDATE "Channel" SET "investmentStyle" = '综合' WHERE name = '大V合集' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '综合' WHERE name = '星星奶爸' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '综合' WHERE name = '科学玩吧' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '综合' WHERE name = '三线文案大锅饭' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '综合' WHERE name = '2030FY' AND "isActive" = true;
UPDATE "Channel" SET "investmentStyle" = '综合' WHERE name = '悟道寻龙' AND "isActive" = true;

-- 验证结果：按投资风格分组统计
SELECT "investmentStyle", COUNT(*) as count,
       string_agg(name, ', ' ORDER BY weight DESC) as channels
FROM "Channel"
WHERE "investmentStyle" IS NOT NULL AND "isActive" = true AND "isListed" = true
GROUP BY "investmentStyle"
ORDER BY count DESC;
