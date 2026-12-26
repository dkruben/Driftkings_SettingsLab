# -*- coding: utf-8 -*-
"""Native battle message panels: optional on event pages, retried only while the page is missing."""
from support import RuntimeTest, game_source, module


class PanelMessagesTests(RuntimeTest):
    def setUp(self):
        super(PanelMessagesTests, self).setUp()
        self.shown, self.scheduled = [], []
        self.player = module(arena=object())
        self.page = None
        app = module(containerManager=module(getContainer=lambda layer: module(getView=lambda: self.page)))
        self.api, _ = game_source('flash/battle/messages.py', {
            'BigWorld': module(player=lambda: self.player),
            'driftkings.core.callbacks': module(callback=lambda delay, function: self.scheduled.append((delay, function))),
            'gui.shared.personality': module(ServicesLocator=module(appLoader=module(getDefBattleApp=lambda: app))),
        })
        self.send = self.api['sendPanelMessage']

    def panel(self, name, *colours):
        def show(colour):
            return lambda key, text: self.shown.append((name, colour, key, text))
        return module(**dict(('as_show%sMessageS' % colour, show(colour)) for colour in colours))

    def test_message_reaches_the_requested_panel_and_colour(self):
        self.page = module(components={'battlePlayerMessages': self.panel('player', 'Green', 'Red'),
                                       'battleVehicleMessages': self.panel('vehicle', 'Gold')})
        self.send('spotted')
        self.send('off', 'Red')
        self.send('hit', 'Gold', 'Vehicle')
        self.assertEqual(self.shown, [('player', 'Green', None, 'spotted'), ('player', 'Red', None, 'off'),
                                      ('vehicle', 'Gold', None, 'hit')])
        self.assertEqual(self.scheduled, [])

    def test_page_without_the_panel_skips_the_message(self):
        # GrinchBattlePage (holiday event) registers no battlePlayerMessages component.
        self.page = module(components={'minimap': module()})
        self.send('spotted')
        self.assertEqual((self.shown, self.scheduled), ([], []))

    def test_panel_without_the_colour_skips_the_message(self):
        self.page = module(components={'battlePlayerMessages': self.panel('player', 'Green')})
        self.send('spotted', 'Pink')
        self.assertEqual((self.shown, self.scheduled), ([], []))

    def test_missing_page_retries_within_the_same_battle_only(self):
        self.send('spotted')
        self.send('late')
        self.assertEqual([delay for delay, _ in self.scheduled], [0.5, 0.5])
        self.page = module(components={'battlePlayerMessages': self.panel('player', 'Green')})
        self.scheduled[0][1]()
        self.player = module(arena=object())
        self.scheduled[1][1]()
        self.assertEqual(self.shown, [('player', 'Green', None, 'spotted')])
        self.assertEqual(len(self.scheduled), 2)
