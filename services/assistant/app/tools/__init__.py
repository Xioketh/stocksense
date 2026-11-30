from dataclasses import dataclass

from langchain_core.tools import BaseTool

from app.rag.matcher import ProductSearch
from app.tools.api_client import StockSenseClient
from app.tools.read_tools import make_read_tools
from app.tools.search_tool import make_search_tool
from app.tools.write_tools import make_write_tools


@dataclass(frozen=True)
class ToolSet:
    """All tools, split by kind. The split IS the allow-list:
    read tools run freely, write tools only after the pause."""

    read: list[BaseTool]
    write: list[BaseTool]

    @property
    def all(self) -> list[BaseTool]:
        return [*self.read, *self.write]

    @property
    def write_names(self) -> set[str]:
        return {t.name for t in self.write}


def make_tools(client: StockSenseClient, search: ProductSearch) -> ToolSet:
    """search is REQUIRED: the app can't silently start without product search.
    Tests pass tests/fake_matcher.FakeMatcher."""
    return ToolSet(
        read=[*make_read_tools(client), make_search_tool(search)],
        write=make_write_tools(client),
    )
