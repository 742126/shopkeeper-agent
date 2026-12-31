"""
额外上下文补全节点

负责在 SQL 生成前补齐不来自召回结果、但模型必须知道的运行环境信息
当前包括日期信息和数据库方言/版本，后续可继续扩展权限、租户、时区等上下文
"""

from datetime import date, datetime

from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.state import DataAgentState, DateInfoState, DBInfoState
from app.core.log import logger


def _to_date(date_id: int) -> date:
    """把 yyyyMMdd 整数形式的 date_id 转成 date"""
    return datetime.strptime(str(date_id), "%Y%m%d").date()


async def add_extra_context(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """补齐 SQL 生成所需的日期和数据库环境信息"""

    writer = runtime.stream_writer
    step = "增加额外上下文"
    writer({"type": "progress", "step": step, "status": "running"})
    try:
        dw_mysql_repository = runtime.context["dw_mysql_repository"]

        # 当前日期信息会帮助模型处理“今天 本月 本季度 最近 N 天”等相对时间表达
        # 数仓只覆盖固定历史区间，用运行时今天会让“本月/最近三个月”查空，
        # 因此以数据中的最大日期作为业务今天，并把数据覆盖区间一并交给模型
        min_date_id, max_date_id = await dw_mysql_repository.get_date_range()
        if max_date_id is None:
            today = date.today()
            data_range = "未知"
        else:
            today = _to_date(max_date_id)
            data_range = f"{_to_date(min_date_id)} ~ {_to_date(max_date_id)}"
        date_str = today.strftime("%Y-%m-%d")
        weekday = today.strftime("%A")
        quarter = f"Q{(today.month - 1) // 3 + 1}"
        date_info = DateInfoState(
            date=date_str, weekday=weekday, quarter=quarter, data_range=data_range
        )

        # 数据库方言和版本会影响函数名 日期运算 limit 语法等 SQL 细节
        db = await dw_mysql_repository.get_db_info()
        db_info = DBInfoState(**db)
        logger.info(f"数据库信息：{db_info}")
        logger.info(f"日期信息：{date_info}")

        writer({"type": "progress", "step": step, "status": "success"})
        return {"date_info": date_info, "db_info": db_info}

    except Exception as e:
        logger.error("{} failed: {}", step, type(e).__name__)
        writer({"type": "progress", "step": step, "status": "error"})
        raise
