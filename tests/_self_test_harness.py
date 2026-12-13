import asyncio

from mac_maestro.native_fixture import NativeFixture


class FakeFixture(NativeFixture):
    delay = 0
    instances = []
    hook = staticmethod(lambda phase: None)

    async def prepare(self):
        self.instances.append(self)
        await asyncio.sleep(self.delay)
        self.hook("compile")

    async def launch(self, *, prefer_clear_space=False):
        self.launch_attempted = True
        self.hook("launch")

    async def cleanup(self):
        self.hook("cleanup")
        self.cleaned = True
