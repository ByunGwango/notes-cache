#!/usr/bin/env python3
"""Classify GPCREducation补全 PDFs into GPCR-style subject folders.
Usage: gp_classify.py [--dry] [--only-move]
Moves files, updates jobs_next_all.json and zldl_many_state.json paths."""
import os, sys, json, re, shutil

WORK = '/storage/emulated/0/Download/资料/VOMEBOOK补全/_work'
BASE = '/storage/emulated/0/Download/资料/GPCREducation补全'
JOBS = os.path.join(WORK, 'jobs_next_all.json')
STATE = os.path.join(WORK, 'zldl_many_state.json')


def _classify_base(title):
    t = title
    # special collections
    if '青年自学丛书' in t or '十万个为什么' in t:
        if '十万个为什么' in t:
            return '青年自学丛书/十万个为什么'
        return '青年自学丛书'
    if '自然辩证法' in t:
        return '《自然辩证法》杂志'

    # avoid school-name false positives (e.g. 农业初级中学-语文)
    sub = re.sub(r'农业(初级)?中学|农业高中', '中学', t)

    if '生理卫生' in sub:
        return '生物/生物医学'

    # 工业/工农业基础知识
    if '工业基础知识' in sub or '工农业基础知识' in sub:
        if '化工' in sub:
            return '化学/0、中学化学教材'
        if any(k in sub for k in ['机械', '机电', '理工', '电工']):
            return '物理/1、中学物理教材'
        if '农业' in sub:
            return '生物/0、生物学在農业中的应用'
        return '综合/常识'

    # languages
    if '俄语' in sub:
        return '外语/俄语'
    if '日语' in sub:
        return '外语/日语'
    if '德语' in sub:
        return '外语/德语'
    if '法语' in sub:
        return '外语/法语'
    if '英语' in sub:
        if '小学' in t:
            return '英语/0、中小学英语教材/小学英语'
        if '广播' in t:
            return '英语/业余外语广播讲座'
        if '大学' in t:
            return '英语/1、大学英语教材'
        if '课外读物' in t or '读物' in t:
            return '英语/英语课外读物'
        if '会话' in t or '手册' in t:
            return '英语/工作英语会话手册'
        if '科技' in t:
            return '英语/科技英语'
        return '英语/0、中小学英语教材'

    # Chinese
    if any(k in sub for k in ['语文', '汉语', '文学', '写作', '作文', '阅读', '语法', '修辞',
                              '拼音', '注音', '识字', '文选', '诗词', '鲁迅', '应用文',
                              '文章体裁', '字帖', '钢笔字', '毛笔字']):
        if '小学' in t:
            return '语文/中小学语文教材/小学语文'
        if any(k in t for k in ['教学参考', '备课', '指导', '教改', '教学参考材料']):
            return '语文/中小学语文教材/语文教学参考资料'
        if any(k in t for k in ['大学', '写作', '文学', '汉语', '应用文', '文选', '语法',
                                '修辞', '诗词', '文体']):
            return '语文/大学语文'
        return '语文/中小学语文教材'

    # math
    if any(k in sub for k in ['数学', '算术', '代数', '几何', '三角', '微积分', '概率',
                              '统计', '数学用表', '对数表', '珠算', '解析几何', '数学分析']):
        if any(k in t for k in ['数学分析', '高等数学', '微积分', '大学']):
            return '数学/高等数学'
        if '小学' in t or ('算术' in sub and '中学' not in t):
            return '数学/0、中小学数学教材/小学数学-算术'
        if any(k in sub for k in ['代数', '平面几何', '立体几何', '几何', '三角', '解析几何']) \
                and not any(k in t for k in ['中学', '课本', '试用课本', '小学']):
            return '数学/初等数学/代数' if '代数' in sub else '数学/初等数学/几何'
        if any(k in sub for k in ['应用', '统计', '概率']):
            return '数学/应用数学'
        if '专业' in t:
            return '数学/专业数学'
        return '数学/0、中小学数学教材'

    # physics
    if any(k in sub for k in ['物理', '机电', '机械', '电工', '雷达', '无线电', '晶体管', '半导体']):
        if '大学' in t or '高等' in t:
            return '物理/2、大学物理教材'
        return '物理/1、中学物理教材'

    # chemistry
    if any(k in sub for k in ['化学', '化工', '化肥', '试剂']):
        if any(k in sub for k in ['药物', '医用', '药剂', '分析化学']):
            return '化学/医用化学'
        if any(k in sub for k in ['农药', '农用', '肥料']):
            return '化学/1、農业化学'
        if any(k in sub for k in ['工业', '化工企业']):
            return '化学/2、工业化学'
        return '化学/0、中学化学教材'

    # medicine / health professional textbooks
    med = any(k in sub for k in ['中医', '中药', '药理', '药剂', '诊断', '外科', '五官',
                                 '解剖', '护理', '方剂', '针灸', '草药', '新医疗法',
                                 '西医', '防治学', '妇儿', '外伤', '眼科', '药物学',
                                 '半工读', '护士', '医学', '新医学', '中医学'])
    if med:
        if '赤脚医生' in sub:
            return '生物/赤脚医生'
        return '生物/生物医学'

    # agriculture
    if any(k in sub for k in ['农业基础知识', '农业', '作物', '畜牧', '兽医', '土壤', '肥料',
                              '农机', '养殖', '造林', '植树', '育种', '植保', '栽培', '养鱼']):
        return '生物/0、生物学在農业中的应用'

    # politics
    if any(k in sub for k in ['政治', '哲学', '辩证唯物主义', '历史唯物主义', '社会发展史',
                              '马列', '毛泽东', '毛主席', '思想政治', '儒法斗争']):
        return '政治'

    # history / geography
    if '历史' in sub:
        return '历史'
    if any(k in sub for k in ['地理', '地图', '气象', '天气', '地震', '水文', '天文']):
        if '地震' in sub:
            return '地理/地震'
        if '气象' in sub or '天气' in sub:
            return '地理/天气'
        if '常识' in sub or '知识' in sub:
            return '地理/地理常识'
        return '地理'

    # arts / PE
    if any(k in sub for k in ['音乐', '唱歌', '歌曲', '革命文艺', '文艺']):
        return '艺体/音乐'
    if any(k in sub for k in ['美术', '图画', '宣传画', '美术字']):
        return '艺体/美术'
    if any(k in sub for k in ['体育', '军体']):
        return '艺体/体育'

    # biology
    if any(k in sub for k in ['生物', '植物', '动物', '微生物', '遗传', '卫生', '医学',
                              '解剖', '赤脚医生']):
        if '赤脚医生' in sub:
            return '生物/赤脚医生'
        if '微生物' in sub:
            return '生物/微生物学革命资料汇编'
        if any(k in sub for k in ['卫生', '医学', '解剖']):
            return '生物/生物医学'
        return '生物'

    # general knowledge / rest
    if '常识' in sub:
        return '综合/常识'
    return '其他'



def classify(t):
    # special/early cases
    if re.search(r'招生|升学指导|升学考试|考试大纲|招生考试|高等学校招生|中等专业学校招生|驾驶员考试大纲', t):
        return '综合/招生考试'
    if re.search(r'中华人民共和国宪法|宪法|国际法|国际公法|民法|刑法|婚姻法|国家和法|国家与法|法的理论|法律|法学', t):
        return '政治/法律'
    if '医古文' in t:
        return '生物/生物医学'
    if re.search(r'佛说|妙法莲华经|八大人觉经|佛经|佛教|宗教', t):
        return '政治'
    if re.search(r'建筑简史|建筑史|近代建筑|中国建筑史', t):
        return '历史'
    if re.search(r'学李金玉|形式逻辑|逻辑学', t):
        return '政治'
    if re.search(r'甲骨文字|阿细的先基|被开垦的处女地', t):
        return '语文/大学语文'
    if re.search(r'改病句', t):
        return '语文/中小学语文教材'
    if re.search(r'漆器|收租院', t):
        return '艺体/美术'
    if re.search(r'骨科', t):
        return '生物/生物医学'
    if re.search(r'黑鱼精|算命|降神', t):
        return '综合/常识'
    c = _classify_base(t)
    if c != '其他':
        return c
    sub = re.sub(r'农业(初级)?中学|农业高中', '中学', t)
    # languages expansion
    if re.search(r'俄语|俄文|俄汉|俄译汉|汉译俄|俄罗斯语', t):
        return '外语/俄语'
    if re.search(r'日语|日文|日汉', t):
        return '外语/日语'
    if re.search(r'德语|德文|德汉', t):
        return '外语/德语'
    if re.search(r'法语|法文|法汉', t):
        return '外语/法语'
    if re.search(r'世界语|拉丁语|拉丁文|波兰语|翻译', t):
        return '外语/其他语种'
    if re.search(r'英语|英文|英汉|汉英', t):
        if '小学' in t: return '英语/0、中小学英语教材/小学英语'
        if '广播' in t: return '英语/业余外语广播讲座'
        if '大学' in t: return '英语/1、大学英语教材'
        if '课外读物' in t or '读物' in t: return '英语/英语课外读物'
        if '会话' in t or '手册' in t: return '英语/工作英语会话手册'
        if '科技' in t: return '英语/科技英语'
        if re.search(r'中学|课本|中学英语', t): return '英语/0、中小学英语教材'
        return '英语/1、大学英语教材'
    # Chinese / language and literature (before social/education)
    if re.search(r'语文|汉语|文学|写作|作文|阅读|语法|修辞|拼音|注音|识字|文选|诗词|鲁迅|应用文|文章体裁|字帖|钢笔字|毛笔字|古文|谚语|成语|典故|语言学|语言文字|方言|黎语|苗语|苗族语言|侗族语言|蒙古语|新蒙文|蒙文|切音|普通话|声调|语音|诗歌|诗选|歌谣|红楼梦|水浒|三国演义|西游记|评注|评论|作品选|散文|小说|戏剧|民间文学|外语?', t):
        if re.search(r'方言|语言文字|语言学|黎语|苗族语言|侗族语言|谚语|成语|典故|红楼梦|水浒|评注|评论|作品选|诗歌|诗选|散文|小说|戏剧|民间文学|甲骨文字', t):
            return '语文/大学语文'
        if '医古文' in t:
            return '生物/生物医学'
        if '小学' in t:
            return '语文/中小学语文教材/小学语文'
        if any(k in t for k in ['教学参考','备课','指导','教改','教学参考资料']):
            return '语文/中小学语文教材/语文教学参考资料'
        if re.search(r'中小学|中学|课本|普通话|拼音|注音|识字|扫盲|古文', t):
            return '语文/中小学语文教材'
        if any(k in t for k in ['大学','写作','文学','汉语','应用文','文选','语法','修辞','诗词','文体']):
            return '语文/大学语文'
        return '语文/中小学语文教材'
    # math
    if re.search(r'数学|算术|代数|几何|三角|微积分|概率|统计|运筹|优选法|计算技术|计算数学|珠算|对数表|数学用表|数理逻辑|泛函分析|微分方程|计算方法|正交试验|三算|程序实习|初等函数', t):
        if re.search(r'数理逻辑|泛函分析|微分方程|数学分析|高等数学|微积分|大学', t):
            return '数学/高等数学'
        if '初等函数' in t or '三算' in t or '小学' in t or ('算术' in t and '中学' not in t):
            return '数学/0、中小学数学教材/小学数学-算术' if ('三算' not in t and '小学' in t) else '数学/0、中小学数学教材'
        if any(k in t for k in ['代数','平面几何','立体几何','几何','三角','解析几何']) and not any(k in t for k in ['中学','课本','试用课本','小学']):
            return '数学/初等数学/代数' if '代数' in t else '数学/初等数学/几何'
        if any(k in t for k in ['应用','统计','概率','运筹','优选法','计算','正交试验','程序实习']):
            return '数学/应用数学'
        if '专业' in t: return '数学/专业数学'
        return '数学/0、中小学数学教材'
    if re.search(r'兽医|猪病|畜禽|家畜|畜牧|饲料|饲养', t):
        return '生物/0、生物学在農业中的应用'
    # physics / engineering / machinery
    if re.search(r'物理|理化|工程力学|力学|机电|机械|电工|电子|电路|电机|电器|变电|配电|电气|雷达|无线电|晶体管|半导体|发电|电力|水电站|供暖|通风|泵|压气机|内燃机|热工|热力|制冷|空调|光学|声学|电磁|拖拉机|柴油机|汽车|农机|农业机械|金属工艺|金属材料|金属学|焊接|电焊|切削|刀具|机床|机修|汽轮机|锅炉|造船|船舶|铁路|车务|热处理|铝合金|铸造|车工|铣工|钳工|锻工|制图|测量|测绘|采矿|电真空|高频|冶金|建筑|水利工程|水利|全息|同位素|脉冲技术|模拟集成|放大器|稳压器|电学|仪表|仪器|发动机|喷气|蒸汽机车|机车|车辆|桥梁|隧道|矿井|矿山|钻探|勘探|选矿', t):
        if re.search(r'拖拉机|柴油机|汽车.*修理|农机|农业机械|造林', t) and not re.search(r'汽车电工|机械产品目录', t):
            return '物理/农业物理'
        if re.search(r'小学|中学|初中|理化|基本电学总复习', t):
            return '物理/1、中学物理教材'
        if re.search(r'放大器|稳压器|脉冲技术|电子|电路|电工|同位素', t):
            return '物理/2、大学物理教材' if not re.search(r'修理|机修|机床', t) else '物理/工业物理'
        if re.search(r'水利|水工|建筑|机械|工程|仪器|仪表|发动机|铁路|船舶|电机|电器', t):
            return '物理/工业物理'
        if re.search(r'大学|高等', t):
            return '物理/2、大学物理教材'
        return '物理/工业物理'
    # chemistry
    if re.search(r'化学|化工|化肥|试剂|石油|燃料|塑料|橡胶|制糖|硅酸盐|水泥|玻璃|陶瓷|炼油|聚合|酸碱|药物化学|分析化学|采油|轮胎|沼气|催化|超纯分析', t):
        if re.search(r'药物|医用|药剂|分析化学', t): return '化学/医用化学'
        if re.search(r'农药|农用|肥料|化肥', t): return '化学/1、農业化学'
        if re.search(r'工业|化工|石油|燃料|塑料|橡胶|制糖|炼油|聚合|硅酸盐|水泥|玻璃|陶瓷|采油|轮胎|沼气|催化', t): return '化学/2、工业化学'
        return '化学/0、中学化学教材'
    # medicine / health
    med = re.search(r'医药|精神病|神经|病学|寄生虫|流行病|传染病|中医|中药|药理|药剂|诊断|外科|五官|解剖|护理|方剂|方药|针灸|草药|本草|温病|金匮|伤寒|内经|新医疗法|西医|防治学|妇儿|外伤|眼科|药物学|半工读|护士|医学|新医学|中医学|临床|放射|推拿|整骨|正骨|骨伤|内科|儿科|妇产|卫生|常见病|防治|疗法|药物|营养|健美|防疫|赤脚医生|神农', t)
    if med:
        if '赤脚医生' in t: return '生物/赤脚医生'
        return '生物/生物医学'
    # agriculture / biology
    if re.search(r'农业|农林|作物|畜牧|家畜|兽医|土壤|肥料|农机|养殖|造林|植树|育种|植保|栽培|养鱼|小麦|水稻|棉花|养猪|养牛|养马|养禽|养蚕|种子|林业|林学|森林|木材加工|水产|果树|蔬菜|园艺|公社生产队|农田水利|农具|农产品|耕|灌溉|排灌|茶叶|烟草|集体农庄|国营农场|饲养|饲料', t):
        if '会计' in t:
            return '政治/经济'
        return '生物/0、生物学在農业中的应用'
    if re.search(r'食品|烹调|烹饪', t):
        return '生物/食品'
    if re.search(r'人类化石|猿人|化石|生物科考', t):
        return '生物/生物科考'
    if re.search(r'达尔文|进化论', t):
        return '生物/生物进化论'
    if re.search(r'生物|植物|动物|微生物|遗传|生态|生理|仿生|细菌|病毒|进化|显微镜', t):
        if '微生物' in t: return '生物/微生物学革命资料汇编'
        return '生物'
    # history (catch 史 terms)
    if re.search(r'历史|世界史|中国史|通史|古代史|近代史|现代史|中世纪史|党史|革命史|斗争史|运动史|解放运动|工人运动|对外关系史|外交史|中外关系|考古|文物|史学|史纲|史料|史稿|简史|发展史|文化史|档案史|科学史|技术史|建筑史|各国史|国别史|亚洲各国|欧洲史|非洲史|拉丁美洲史|东南亚史|少数民族|地方志|年谱|大事记|太平天国|辛亥革命|五四运动|抗日战争|解放战争|中史|帝国主义|苏联史|蒙古史|民族学|石棚文化|人类化石', t):
        return '历史'
    # politics / economics
    if re.search(r'政治|哲学|辩证唯物|历史唯物|辩证法|唯物辩正|社会发展史|马列|马克思|恩格斯|列宁|斯大林|毛泽东|毛主席|思想政治|儒法斗争|法家|儒家|社会主义|资本主义|共产主义|共产党|总路线|阶级|路线斗争|整风|反修|批林|批孔|学习辅导|革命|爱国主义|先进人物|学习资料|政法|右派', t):
        return '政治'
    if re.search(r'经济|会计|商品学|商品|商业|工业经济|计划经济|经营管理|人民公社.*管理|工业企业|组织与计划|统计', t):
        return '政治/经济'
    # geography
    if re.search(r'地理|地图|地貌|气候|气象|天气|地震|水文|天文|测绘|疆域|地形|海洋|河流|湖泊|沙漠|草原|自然资源|地质|测风|风观测|英属圭亚那|圭亚那', t):
        if '地震' in t: return '地理/地震'
        if '气象' in t or '天气' in t or '气候' in t or '测风' in t or '风观测' in t: return '地理/天气'
        if '水文' in t or '水利' in t: return '地理'
        if '地质' in t: return '地理'
        if re.search(r'英属圭亚那|圭亚那', t): return '地理/各地区地理'
        return '地理'
    # arts / PE
    if re.search(r'音乐|唱歌|歌曲|歌谣|民歌|唱腔|梆子|乐论|乐记|练习曲|日常练习|声乐|器乐|钢琴|小提琴|大提琴|中音提琴|竖琴|长笛|圆号|双簧管|单簧管|二胡|笛|军乐|合唱|作曲|乐理|五线谱|简谱|演奏|乐器|视唱|练耳|和声|手风琴|口琴|键盘式|歌唱|歌唱', t):
        return '艺体/音乐'
    if re.search(r'美术|图画|绘画|雕塑|版画|宣传画|美术字|书法|摄影|艺术理论', t):
        return '艺体/美术'
    if re.search(r'体育|体育运动|运动训练|运动会|运动竞赛|运动生理|运动医学|运动员|排球|篮球|足球|乒乓球|羽毛球|网球|田径|体操|举重|冰球|游泳|武术|拳|剑术|哑铃|单杠|吊环|平衡木|滑冰|竞走|赛跑|跳远|跳高|长跑|骑马|短跑|棒垒球|棒球|垒球|速度滑冰|教练员|裁判|棋|怎样练习', t):
        return '艺体/体育'
    # science reports / misc reference
    if re.search(r'考察报告|研究报告|学术报告|论文集|专利目录|科学技术研究|科学院|学部委员会', t):
        return '综合/科技'
    if re.search(r'辞典|词典|字典|辞书|索引|书目|目录', t):
        return '综合/工具书'
    if re.search(r'档案|图书馆|出版|新闻|广播|编辑|摄影', t):
        return '综合/文化'
    # education / admissions
    if re.search(r'招生|升学指导|升学考试|考试大纲|招生考试|高等学校招生|中等专业学校招生|升学', t):
        return '综合/招生考试'
    if re.search(r'教育|教学|师范|幼儿|心理学|学校|小学|中学|教师|学生|扫盲|业余|函授|学制|课程|教材|课本|班主任|高校|大学|中专|技工学校|半工半读|勤工俭学|考试|夜校|办学|师资|手工|教具|读书|毕业|升学|儿童|教学经验|自然教学|开门办学', t):
        return '综合/教育'
    # misc subjects and manual-ish
    if re.search(r'军事|战术|战略|枪|炮|舰|航空|飞机|导弹|核|军械|民兵|国防|战争|防空', t):
        return '军事科技'
    if re.search(r'常识|知识|自然科学|少年科学', t):
        return '综合/常识'
    return '其他'



def main():
    dry = '--dry' in sys.argv
    files = []
    for root, _, fs in os.walk(BASE):
        for f in fs:
            if f.lower().endswith('.pdf'):
                files.append(os.path.join(root, f))
    moves = []
    for p in files:
        rel = os.path.relpath(p, BASE)
        title = os.path.splitext(os.path.basename(p))[0]
        cat = classify(title)
        target = os.path.join(BASE, cat, os.path.basename(p))
        if os.path.abspath(target) != os.path.abspath(p):
            moves.append((p, target, cat))
    from collections import Counter
    cnt = Counter(c for _, _, c in moves)
    print('total', len(files), 'to move', len(moves))
    if dry:
        for c, n in sorted(cnt.items()):
            print('%4d %s' % (n, c))
        for p, t, c in moves[:200]:
            print('  ', os.path.relpath(p, BASE), '=>', c)
        return
    for p, target, cat in moves:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.exists(target):
            base, ext = os.path.splitext(target)
            i = 1
            while os.path.exists(base + '_%d' % i + ext):
                i += 1
            target = base + '_%d' % i + ext
        shutil.move(p, target)
    # update jobs / state paths by basename
    tmap = {}
    for p, target, cat in moves:
        tmap[os.path.basename(p)] = target
    for fn in (JOBS, STATE):
        if not os.path.exists(fn):
            continue
        obj = json.load(open(fn))
        n = 0
        if isinstance(obj, list):
            for j in obj:
                if j.get('out') and os.path.basename(j['out']) in tmap:
                    j['out'] = tmap[os.path.basename(j['out'])]
                    n += 1
        elif isinstance(obj, dict):
            d = obj.get('done', {})
            for k, v in d.items():
                if isinstance(v, dict) and v.get('file') and os.path.basename(v['file']) in tmap:
                    v['file'] = tmap[os.path.basename(v['file'])]
                    n += 1
        json.dump(obj, open(fn, 'w'), ensure_ascii=False)
        print('updated', fn, n)
    # report
    lines = ['# GPCREducation补全 分类统计', '', '| 分类 | 文件数 |', '|---|---|']
    for c, n in sorted(cnt.items()):
        lines.append('| %s | %d |' % (c, n))
    open(os.path.join(BASE, '_分类统计.md'), 'w').write('\n'.join(lines) + '\n')


if __name__ == '__main__':
    main()
