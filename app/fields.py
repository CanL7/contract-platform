"""合同字段定义与模型输出结构。"""

from typing import Literal

from pydantic import BaseModel, Field

FieldKey = Literal[
    "contract_title",
    "party_a",
    "party_b",
    "subject",
    "amount",
    "payment",
    "term",
    "breach",
    "termination",
    "dispute",
    "effective",
    "signed_date",
]

FIELD_LABELS: dict[str, str] = {
    "contract_title": "合同名称",
    "party_a": "甲方",
    "party_b": "乙方",
    "subject": "标的与内容",
    "amount": "合同金额",
    "payment": "付款方式",
    "term": "履行期限",
    "breach": "违约责任",
    "termination": "解除条件",
    "dispute": "争议解决",
    "effective": "生效条件",
    "signed_date": "签署日期",
}

FIELD_HINTS: dict[str, str] = {
    "contract_title": "只取文档标题行的合同名称；不含编号、不含“示范文本”字样、不含当事人名称",
    "party_a": "只取首部甲方（采购方/委托方/出租方）全称，有统一社会信用代码可一并带上",
    "party_b": "只取首部乙方（供应方/受托方/承租方）全称，有统一社会信用代码可一并带上",
    "subject": "只取“标的/服务范围/租赁物/货物清单”条款里描述的对象和内容（含名称、型号、数量，表格清单也算）；不得用合同类型或标题代替；没有该条款就留空",
    "amount": "只取合同总价并照抄币种；不要取单价、分期金额或质保金",
    "payment": "付款方式与分期节点，每一期单独一条",
    "term": "只取交付期、服务期或合同有效期，按条款原文引用；不要拼接散落在页面上的数字",
    "breach": "违约责任条款，包括违约金比例或计算方式",
    "termination": "合同解除或终止的条件",
    "dispute": "争议解决方式，包括管辖法院或仲裁机构",
    "effective": "合同生效条件，如签字盖章之日起生效",
    "signed_date": "双方签署日期，格式照抄原文",
}

MULTI_VALUE_KEYS = {"payment"}

FIELD_KEYWORDS: dict[str, tuple[str, ...]] = {
    "contract_title": ("合同", "协议"),
    "party_a": ("甲方", "买方", "委托方", "采购方"),
    "party_b": ("乙方", "卖方", "受托方", "供应方"),
    "subject": ("标的", "货物", "服务内容", "范围", "型号", "规格"),
    "amount": ("总价", "总额", "总金额", "合同金额", "价款", "人民币", "￥"),
    "payment": ("付款", "支付", "预付", "尾款", "分期", "结算"),
    "term": ("期限", "交付", "服务期", "有效期", "自", "至"),
    "breach": ("违约", "赔偿", "滞纳金"),
    "termination": ("解除", "终止", "中止"),
    "dispute": ("争议", "仲裁", "诉讼", "管辖", "法院"),
    "effective": ("生效", "签字", "盖章"),
    "signed_date": ("签署", "签订", "年月日"),
}


class FieldHit(BaseModel):
    key: FieldKey = Field(description="字段名，只能取给定的 key")
    value: str = Field(description="字段值，可直接展示的完整表述")
    quote: str = Field(description="原文摘录，必须从输入片段逐字复制，不得改写")
    page: int | None = Field(default=None, description="页码，从 1 开始")


class ChunkExtraction(BaseModel):
    fields: list[FieldHit] = Field(default_factory=list, description="片段中明确出现的字段；没有把握就不要输出")
