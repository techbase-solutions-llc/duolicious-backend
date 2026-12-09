-- 0106_quick_questions_more.sql (TEC-2352)
-- 12 more choice questions for the weekly quick question. 14 are live; by
-- 8 Dec 2026, 8 have had a week, 4 are drafted for 13 Dec to 3 Jan and 2 are
-- left, so the bank runs dry in January. These follow the 0067 rules: a
-- choice question only, text of 120 characters at most, option labels of 40
-- at most, keys that never change, nothing about plural marriage.
-- Text: ahavah-admin/docs/social/2026-12-08-new-questions.md.
--
-- Seeded inactive. The owner reads each in Admin > Questions and switches on
-- the ones he wants; only an active question is drafted into a week, and a
-- week still waits for his approval. Sorts 141 to 152 put them after the 14
-- live questions and before the written ones (200 on).
--
-- ON CONFLICT DO NOTHING, so a second run never undoes his edits. Never edit
-- once shipped; a change is the next number.

INSERT INTO prompt_bank (key, text, category, format, options, active, sort) VALUES
  ('snowy-or-warm', 'Would you rather spend the winter somewhere snowy or somewhere warm?',
   'Would you rather', 'either_or',
   '[{"key":"snowy","label":"Somewhere snowy"},{"key":"warm","label":"Somewhere warm"}]', FALSE, 141),
  ('letter-or-call', 'Would you rather get a handwritten letter or a long phone call?',
   'Would you rather', 'either_or',
   '[{"key":"letter","label":"A handwritten letter"},{"key":"call","label":"A long phone call"}]', FALSE, 142),
  ('garden-or-workshop', 'Would you rather have a big garden or a well-stocked workshop?',
   'Would you rather', 'either_or',
   '[{"key":"garden","label":"A big garden"},{"key":"workshop","label":"A well-stocked workshop"}]', FALSE, 143),
  ('bread-or-grill', 'Would you rather bake the bread for the feast or work the grill?',
   'Would you rather', 'either_or',
   '[{"key":"bread","label":"Baking the bread"},{"key":"grill","label":"Working the grill"}]', FALSE, 144),
  ('rainy-free-day', 'A free day and it is raining. Do you stay in or go out anyway?',
   'Mornings, evenings and how you rest', 'either_or',
   '[{"key":"in","label":"Staying in"},{"key":"out","label":"Going out anyway"}]', FALSE, 145),
  ('evening-wind-down', 'How do you like to end the day?',
   'Mornings, evenings and how you rest', 'pick_one',
   '[{"key":"book","label":"A good book"},{"key":"walk","label":"A walk"},{"key":"talk","label":"A long talk"},{"key":"early","label":"An early night"}]', FALSE, 146),
  ('feasts-near-or-far', 'For the feasts, do you prefer a big gathering away or keeping them close to home?',
   'Family life and traditions', 'either_or',
   '[{"key":"away","label":"A big gathering away"},{"key":"home","label":"Close to home"}]', FALSE, 147),
  ('scripture-together', 'How do you most like to read Scripture?',
   'Family life and traditions', 'pick_one',
   '[{"key":"alone","label":"Alone and quietly"},{"key":"aloud","label":"Aloud with others"},{"key":"listen","label":"Listening to it read"}]', FALSE, 148),
  ('raise-a-family', 'Would you rather raise a family where you grew up or somewhere new?',
   'Family life and traditions', 'either_or',
   '[{"key":"home","label":"Back home"},{"key":"new","label":"Somewhere new"}]', FALSE, 149),
  ('pack-light', 'Do you pack light or pack for every possibility?',
   'Little preferences that reveal a lot', 'either_or',
   '[{"key":"light","label":"Packing light"},{"key":"everything","label":"Packing for everything"}]', FALSE, 150),
  ('leftovers', 'Leftovers: better the next day or never again?',
   'Little preferences that reveal a lot', 'either_or',
   '[{"key":"better","label":"Better the next day"},{"key":"never","label":"Never again"}]', FALSE, 151),
  ('ask-directions', 'Lost in a new town, do you ask for directions or work it out yourself?',
   'Little preferences that reveal a lot', 'either_or',
   '[{"key":"ask","label":"Asking someone"},{"key":"alone","label":"Working it out alone"}]', FALSE, 152)
ON CONFLICT (key) DO NOTHING;
