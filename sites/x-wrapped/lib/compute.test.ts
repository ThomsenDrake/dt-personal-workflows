import assert from 'node:assert/strict'
import { test } from 'node:test'
import { buildExample } from './example.ts'
import { pacificToUtc, zonedParts } from './dates.ts'
import { classify } from './persona.ts'
import { mapTweet } from './xapi.ts'
import { isLaugh, countThanks, mentionsWife } from './text.ts'

test('Pacific wall time converts across PST and PDT', () => {
  assert.equal(pacificToUtc('2026-01-15', 0, 0), '2026-01-15T08:00:00.000Z')
  assert.equal(pacificToUtc('2026-07-01', 0, 0), '2026-07-01T07:00:00.000Z')
  assert.equal(zonedParts('2026-01-15T08:00:00.000Z').date, '2026-01-15')
  assert.equal(zonedParts('2026-07-01T07:00:00.000Z').hour, 0)
})

test('persona rule matches mixes from the reference site', () => {
  assert.equal(classify(3313, 5901, 6554, 6622).id, 'commentator')
  assert.equal(classify(5764, 13691, 881, 12914).id, 'allrounder')
  assert.equal(classify(2422, 43393, 354, 118).id, 'reply')
  assert.equal(classify(1463, 3258, 9188, 57295).id, 'curator')
  assert.equal(classify(14852, 5320, 413, 2513).id, 'broadcaster')
  assert.equal(classify(22, 48, 10, 20).id, 'allrounder')
  assert.equal(classify(0, 0, 0, 0).id, 'quiet')
})

test('laugh, thanks, and wife match the homepage definitions', () => {
  assert.equal(isLaugh('that is lol.'), true)
  assert.equal(isLaugh('lolly'), false)
  assert.equal(isLaugh('😂'), true)
  assert.equal(countThanks('thanks, thank you, thanks'), 3)
  assert.equal(mentionsWife("my wife's car"), true)
})

test('mapTweet classifies replies, quotes, reposts, and media', () => {
  const mapped = mapTweet(
    {
      id: '100',
      text: 'RT @ThomsenDrake: hi',
      created_at: '2026-03-01T18:00:00.000Z',
      referenced_tweets: [{ type: 'retweeted', id: '9' }],
      public_metrics: { like_count: 0, impression_count: 0, reply_count: 0, retweet_count: 0, quote_count: 0, bookmark_count: 0 },
    },
    {
      tweets: [{ id: '9', author_id: '796393355974443008' }],
      users: [{ id: '796393355974443008', username: 'ThomsenDrake' }],
    },
  )
  assert.equal(mapped?.type, 'repost')
  assert.equal(mapped?.repostOfHandle, 'ThomsenDrake')

  const reply = mapTweet(
    {
      id: '101',
      text: 'lol thanks',
      created_at: '2026-03-02T18:00:00.000Z',
      in_reply_to_user_id: '42',
      referenced_tweets: [{ type: 'replied_to', id: '8' }],
      attachments: { media_keys: ['m1'] },
      note_tweet: { text: 'lol thanks, the long text' },
    },
    { media: [{ media_key: 'm1', type: 'animated_gif' }], tweets: [{ id: '8', author_id: '42' }], users: [{ id: '42', username: 'ex_bao' }] },
  )
  assert.equal(reply?.type, 'reply')
  assert.equal(reply?.replyToHandle, 'ex_bao')
  assert.equal(reply?.gifs, 1)
  assert.equal(reply?.text, 'lol thanks, the long text')
})

test('example corpus is labeled, internally consistent, and covers every board', () => {
  const { cohort, users } = buildExample()
  assert.equal(cohort.example, true)
  assert.equal(cohort.host, 'ThomsenDrake')
  assert.equal(cohort.hostId, '796393355974443008')
  assert.equal(cohort.counted, 6)
  assert.equal(cohort.followersListed, 8)
  assert.ok(users.every((u) => u.example && u.handle.startsWith('ex_') && u.bio.includes('EXAMPLE DATA')))
  assert.ok(users.every((u) => u.topPosts.byLikes.every((p) => p.url === null)))

  const titles = Object.fromEntries(users.map((u) => [u.handle, u.persona.id]))
  assert.deepEqual(titles, {
    ex_ada: 'reply',
    ex_bao: 'curator',
    ex_cio: 'broadcaster',
    ex_dez: 'commentator',
    ex_emi: 'allrounder',
    ex_fox: 'reply',
  })

  for (const user of users) {
    const t = user.totals
    assert.equal(t.originals + t.replies + t.quotes + t.retweets, t.posts)
    assert.equal(user.mix.originals + user.mix.replies + user.mix.quotes + user.mix.retweets, 100)
    assert.equal(user.days.reduce((s, [, n]) => s + n, 0), t.posts)
  }
  assert.equal(cohort.totals.posts, users.reduce((s, u) => s + u.totals.posts, 0))
  assert.equal(cohort.totals.likes, users.reduce((s, u) => s + u.totals.likes, 0))
  assert.equal(cohort.totals.views, users.reduce((s, u) => s + u.totals.views, 0))

  const day = new Map<string, number>()
  for (const user of users) for (const [d, n] of user.days) day.set(d, (day.get(d) ?? 0) + n)
  const max = Math.max(...day.values())
  assert.equal(cohort.busiestDay?.posts, max)

  for (const [name, rows] of Object.entries(cohort.boards)) {
    assert.ok(rows.length >= 3, `${name} has ${rows.length} rows`)
  }
  assert.ok(cohort.pairs.length >= 3)
  assert.equal(new Set(cohort.signatureWords.map((s) => s.word)).size, cohort.signatureWords.length)
  assert.equal(cohort.signatureWords.length, 6)
  assert.ok(cohort.personas.map((p) => p.title).includes('The Reply Guy'))
  assert.ok(users.find((u) => u.handle === 'ex_cio')!.badges.some((b) => b.id === 'viral'))
  assert.ok(users.find((u) => u.handle === 'ex_dez')!.badges.some((b) => b.id === 'gif'))
  assert.ok(users.every((u) => u.bio.startsWith('EXAMPLE DATA')))
})
